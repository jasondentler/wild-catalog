"""Bounded preview-first sequence execution, independent of HTTP session storage."""

import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from wild_catalog.burst.evidence import EvidenceContext, EvidencePolicy, confident_taxon
from wild_catalog.burst.grouping import GroupingPolicy, group_frames
from wild_catalog.burst.keyframes import KeyframePolicy, select_keyframes
from wild_catalog.burst.previews import PreviewFeatures, describe_preview
from wild_catalog.burst.selective_classification import SelectiveClassifier, SubjectIdentification
from wild_catalog.burst.tracking import SubjectTracker, TrackingPolicy
from wild_catalog.burst.verification import VerificationPolicy, verify_frame
from wild_catalog.conversion.format_sniffing import ImageFormat, sniff_image_format
from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.representations import (
    ImageAsset,
    ImageRepresentation,
    RepresentationProvider,
)
from wild_catalog.core.errors import WildCatalogError
from wild_catalog.core.types import Detection, GpsCoordinates
from wild_catalog.identify_pipeline.batch_models import (
    AssetRequest,
    BatchFrameResult,
    BatchObject,
    FrameSpec,
    RepresentationSpec,
    TaxonHypothesis,
)
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline
from wild_catalog.identify_pipeline.prediction import Prediction

logger = logging.getLogger(__name__)
AssetReader = Callable[[AssetRequest], bytes | None]
AssetReady = Callable[[AssetRequest], bool]


@dataclass(frozen=True, slots=True)
class BurstMetrics:
    preview_decode_attempts: int = 0
    reduced_preview_decodes: int = 0
    full_decode_attempts: int = 0
    detector_inputs: int = 0
    classifier_inputs: int = 0
    reused_classifier_inputs: int = 0
    fallback_frames: int = 0


@dataclass(frozen=True, slots=True)
class BurstWindowProgress:
    requested: tuple[AssetRequest, ...]
    results: tuple[BatchFrameResult, ...]
    completed: bool
    metrics: BurstMetrics


class AssetUnavailableError(Exception):
    """Declared input is missing or does not match its manifest."""


class BurstWindow:
    """One bounded window of manifest-adjacent frames.

    The transport retains requested encoded assets. No decoded images are
    retained across calls. Full-quality escalation suspends at the current
    frame without repeating completed work. Partial results are provisional:
    later conflicting evidence can flag earlier track members for review.
    """

    def __init__(
        self,
        frames: Sequence[FrameSpec],
        *,
        grouping: GroupingPolicy | None = None,
        keyframes: KeyframePolicy | None = None,
        verification: VerificationPolicy | None = None,
        tracking: TrackingPolicy | None = None,
        evidence: EvidencePolicy | None = None,
        max_consecutive_preview_fallbacks: int = 2,
    ) -> None:
        self.frames = tuple(frames)
        self._grouping = grouping or GroupingPolicy()
        self._keyframes = keyframes or KeyframePolicy()
        self._verification = verification or VerificationPolicy()
        self._evidence = evidence or EvidencePolicy()
        self._tracker = SubjectTracker(tracking)
        self._classifier = SelectiveClassifier(self._evidence)
        if max_consecutive_preview_fallbacks < 1:
            raise ValueError("Preview fallback limit must be positive")
        self._fallback_limit = max_consecutive_preview_fallbacks
        self._preview_fallback_streak = 0
        if len(self.frames) > self._grouping.max_group_frames:
            raise ValueError("Window exceeds configured grouping limit")
        if len({frame.frame_id for frame in self.frames}) != len(self.frames):
            raise ValueError("Duplicate frame IDs")
        self._prefix = self.frames[0].frame_id if self.frames else "empty"
        self._planned = False
        self._group_starts: set[str] = set()
        self._singletons: set[str] = set()
        self._selected: set[str] = set()
        self._preview_failures: dict[str, str] = {}
        self._pending_full: str | None = None
        self._results: list[BatchFrameResult] = []
        self._metrics = BurstMetrics()

    @staticmethod
    def _request(frame: FrameSpec, spec: RepresentationSpec) -> AssetRequest:
        return AssetRequest(
            frame_id=frame.frame_id, representation_id=spec.representation_id, role=spec.role,
        )

    @staticmethod
    def _known_gps(frame: FrameSpec) -> bool:
        return frame.gps is not None or frame.gps_absent

    def progress(self) -> BurstWindowProgress:
        requested: tuple[AssetRequest, ...] = ()
        if not self._planned:
            requested = tuple(
                self._request(frame, spec)
                for frame in self.frames
                if self._known_gps(frame) and (spec := frame.preview_spec()) is not None
            )
        elif self._pending_full is not None:
            frame = self.frames[len(self._results)]
            requested = (self._request(frame, frame.full_spec()),)
        return BurstWindowProgress(
            requested, tuple(self._results), len(self._results) == len(self.frames), self._metrics,
        )

    def _count(self, field: str, amount: int = 1) -> None:
        self._metrics = replace(self._metrics, **{field: getattr(self._metrics, field) + amount})

    def _break(self) -> None:
        self._tracker.break_sequence()
        self._classifier.break_sequence()

    def _asset(
        self, frame: FrameSpec, spec: RepresentationSpec, read: AssetReader,
    ) -> ImageAsset:
        content = read(self._request(frame, spec))
        if content is None:
            raise AssetUnavailableError("representation_unavailable")
        if spec.byte_count is not None and len(content) != spec.byte_count:
            raise AssetUnavailableError("asset_size_mismatch")
        if spec.sha256 is not None and hashlib.sha256(content).hexdigest() != spec.sha256:
            raise AssetUnavailableError("asset_digest_mismatch")
        return ImageAsset(
            frame.source_id, spec.representation_id, spec.filename, content, frame.develop_id,
        )

    def _load(
        self,
        frame: FrameSpec,
        spec: RepresentationSpec,
        read: AssetReader,
        provider: RepresentationProvider,
        *,
        asset: ImageAsset | None = None,
    ) -> ImageRepresentation:
        if asset is None:
            asset = self._asset(frame, spec, read)
        if spec.role == "preview":
            self._count("preview_decode_attempts")
            representation = provider.supplied_preview(asset)
        else:
            self._count("full_decode_attempts")
            representation = provider.full_quality(asset)
        if spec.width is not None and representation.dimensions != (spec.width, spec.height):
            representation.image.close()
            raise AssetUnavailableError("asset_dimensions_mismatch")
        return representation

    @staticmethod
    def _gps(frame: FrameSpec, representation: ImageRepresentation) -> GpsCoordinates | None:
        if frame.gps is not None:
            return GpsCoordinates(frame.gps.latitude, frame.gps.longitude)
        if frame.gps_absent:
            return None
        return representation.gps_coordinates

    def _planning_features(
        self, frame: FrameSpec, spec: RepresentationSpec,
        read: AssetReader, provider: RepresentationProvider,
    ) -> PreviewFeatures | None:
        asset = self._asset(frame, spec, read)
        if sniff_image_format(asset.content, asset.filename) == ImageFormat.JPEG:
            self._count("preview_decode_attempts")
            planning = provider.jpeg_planning_preview(asset)
            try:
                dimensions = planning.original_dimensions
                if spec.width is not None and dimensions != (spec.width, spec.height):
                    raise AssetUnavailableError("asset_dimensions_mismatch")
                if planning.reduced:
                    self._count("reduced_preview_decodes")
                descriptor = describe_preview(planning.image)
                if descriptor is None:
                    return None
                # Draft JPEG dimensions may be rounded; use exact original aspect.
                return replace(descriptor, aspect_ratio=dimensions[0] / dimensions[1])
            finally:
                planning.image.close()
        representation = self._load(frame, spec, read, provider, asset=asset)
        try:
            return describe_preview(representation.image)
        finally:
            representation.image.close()

    def _plan(self, read: AssetReader, provider: RepresentationProvider) -> None:
        features: dict[str, PreviewFeatures] = {}
        for frame in self.frames:
            spec = frame.preview_spec()
            if not self._known_gps(frame):
                self._preview_failures[frame.frame_id] = "gps_context_unknown"
                continue
            if spec is None:
                self._preview_failures[frame.frame_id] = "preview_not_declared"
                continue
            try:
                descriptor = self._planning_features(frame, spec, read, provider)
                if descriptor is not None:
                    features[frame.frame_id] = descriptor
                else:
                    self._preview_failures[frame.frame_id] = "small_preview"
            except Exception as exc:
                logger.info("Preview planning failed: %s", type(exc).__name__)
                self._preview_failures[frame.frame_id] = "preview_unavailable"

        for group in group_frames(self.frames, features, self._grouping):
            self._group_starts.add(group.frame_ids[0])
            if len(group.frame_ids) == 1:
                self._singletons.add(group.frame_ids[0])
            else:
                self._selected.update(
                    item.frame_id
                    for item in select_keyframes(group.frame_ids, features, self._keyframes)
                )
        self._planned = True

    def _classify(
        self,
        pipeline: IdentifyPipeline,
        representation: ImageRepresentation,
        frame: FrameSpec,
        detection: Detection,
        *,
        geographic_prior_taxon_ids: frozenset[int] | None = None,
    ) -> tuple[Prediction, ...]:
        self._count("classifier_inputs")
        if geographic_prior_taxon_ids is None:
            result = pipeline.classify_detection(
                representation.image, detection, self._gps(frame, representation),
                common_name_language=frame.common_name_language,
            )
        else:
            result = pipeline.classify_detection(
                representation.image, detection, self._gps(frame, representation),
                common_name_language=frame.common_name_language,
                geographic_prior_taxon_ids=geographic_prior_taxon_ids,
            )
        try:
            return tuple(result.predictions)
        finally:
            crop = result.cropped_image
            if crop is not None and crop is not representation.image:
                crop.close()

    def _object(
        self, item: SubjectIdentification, *, independent: bool = False,
        geometry_clipped: bool = False,
    ) -> BatchObject:
        box = item.detection.box
        track_id = item.track_id if independent else f"{self._prefix}:{item.track_id}"
        return BatchObject(
            bounding_box=(box.xmin, box.ymin, box.xmax, box.ymax),
            geometry_clipped=geometry_clipped,
            predictions=tuple(
                TaxonHypothesis(
                    confidence=p.confidence,
                    taxonomy=p.taxonomy,
                    common_names=p.taxonomy_common_names,
                    canonical_namespace=p.canonical_taxon.namespace if p.canonical_taxon else None,
                    canonical_taxon_id=p.canonical_taxon.accepted_id if p.canonical_taxon else None,
                )
                for p in item.predictions
            ),
            track_id=track_id,
            identification_provenance=item.provenance,
            evidence_frame_ids=item.evidence_frame_ids,
            conflict_evidence_frame_ids=item.conflict_evidence_frame_ids,
            review_required=item.review_required,
            reason=item.reason,
        )

    @staticmethod
    def _result(
        frame: FrameSpec,
        representation: ImageRepresentation,
        objects: tuple[BatchObject, ...],
        fallback: str | None = None,
    ) -> BatchFrameResult:
        width, height = representation.dimensions
        status = "no_detection"
        if objects:
            status = "uncertain" if any(obj.review_required for obj in objects) else "identified"
        return BatchFrameResult(
            frame_id=frame.frame_id,
            status=status,
            coordinate_space=representation.coordinate_space,
            width=width,
            height=height,
            objects=objects,
            fallback_reason=fallback,
        )

    def _flag_conflicts(self, objects: tuple[BatchObject, ...]) -> None:
        conflicts = {
            item.track_id: item.conflict_evidence_frame_ids
            for item in objects
            if item.conflict_evidence_frame_ids
        }
        if not conflicts:
            return
        for index, result in enumerate(self._results):
            updated = tuple(
                item.model_copy(update={
                    "review_required": True,
                    "conflict_evidence_frame_ids": conflicts[item.track_id],
                }) if item.track_id in conflicts else item
                for item in result.objects
            )
            if updated != result.objects:
                self._results[index] = result.model_copy(update={
                    "objects": updated, "status": "uncertain",
                })

    def _preview(
        self,
        frame: FrameSpec,
        spec: RepresentationSpec,
        read: AssetReader,
        provider: RepresentationProvider,
        pipeline: IdentifyPipeline,
    ) -> BatchFrameResult | str:
        representation = self._load(frame, spec, read, provider)
        try:
            self._count("detector_inputs")
            detections = pipeline.detect_pixels(representation.image)
            verified = verify_frame(
                frame.frame_id, representation.image, detections,
                is_preview=True, policy=self._verification,
            )
            if verified.requires_full_quality:
                return verified.reasons[0]
            tracked = self._tracker.advance(verified)
            gps = self._gps(frame, representation)
            signature = None
            signature_provider = getattr(pipeline, "geographic_prior_signature", None)
            if gps is not None and callable(signature_provider):
                try:
                    candidate = signature_provider(gps)
                    if isinstance(candidate, frozenset):
                        signature = candidate
                except Exception as exc:
                    logger.info("Geographic prior snapshot unavailable: %s", type(exc).__name__)
            context = EvidenceContext.for_prior(
                gps, frame.common_name_language, frame.develop_id, "supplied_preview", signature,
            )
            result = self._classifier.classify_frame(
                tracked, context,
                lambda detection: self._classify(
                    pipeline, representation, frame, detection,
                    geographic_prior_taxon_ids=signature,
                ),
                keyframe=frame.frame_id in self._selected,
            )
            clipped = {obs.detection for obs in verified.subjects if obs.geometry_clipped}
            objects = tuple(
                self._object(item, geometry_clipped=item.detection in clipped)
                for item in result.subjects
            )
            self._flag_conflicts(objects)
            # A credible conflicting direct result must be exposed for review.
            # Other uncertain preview identifications request full quality.
            if any(obj.review_required for obj in objects) and not any(
                obj.conflict_evidence_frame_ids for obj in objects
            ):
                return "uncertain_preview_identification"
            self._count("reused_classifier_inputs", result.reused_inputs)
            return self._result(frame, representation, objects)
        finally:
            representation.image.close()

    def _full(
        self,
        frame: FrameSpec,
        reason: str,
        read: AssetReader,
        provider: RepresentationProvider,
        pipeline: IdentifyPipeline,
    ) -> BatchFrameResult:
        representation = self._load(frame, frame.full_spec(), read, provider)
        try:
            self._count("detector_inputs")
            detections = pipeline.detect_pixels(representation.image)
            verified = verify_frame(
                frame.frame_id, representation.image, detections,
                is_preview=False, policy=self._verification,
            )
            partial_geometry = "invalid_geometry" in verified.reasons
            if partial_geometry and not verified.subjects:
                raise AssetUnavailableError("invalid_geometry")
            objects = []
            for index, observation in enumerate(verified.subjects):
                predictions = self._classify(pipeline, representation, frame, observation.detection)
                item = SubjectIdentification(
                    f"{self._prefix}:independent:{frame.frame_id}:{index}",
                    observation.detection, predictions, "direct", (frame.frame_id,),
                    (
                        "full_quality_clipped_geometry" if observation.geometry_clipped
                        else "full_quality_partial_geometry" if partial_geometry
                        else "full_quality_fallback"
                    ),
                    (
                        partial_geometry
                        or not observation.reusable
                        or confident_taxon(predictions, self._evidence) is None
                    ),
                )
                objects.append(self._object(
                    item, independent=True, geometry_clipped=observation.geometry_clipped,
                ))
            return self._result(frame, representation, tuple(objects), reason)
        finally:
            representation.image.close()

    @staticmethod
    def _failed(frame: FrameSpec, exc: Exception, reason: str | None) -> BatchFrameResult:
        if isinstance(exc, AssetUnavailableError):
            code = str(exc)
        elif isinstance(exc, WildCatalogError):
            code = exc.code
        elif isinstance(exc, (PreviewUnavailableError, OSError)):
            code = "representation_unavailable"
        else:
            logger.error("Burst frame failed: %s", type(exc).__name__)
            code = "internal_server_error"
        return BatchFrameResult(
            frame_id=frame.frame_id, status="failed", error_code=code, fallback_reason=reason,
        )

    def advance(
        self,
        read: AssetReader,
        ready: AssetReady,
        provider: RepresentationProvider,
        pipeline: IdentifyPipeline,
    ) -> BurstWindowProgress:
        """Advance until an unresolved requested asset or completion.

        ready includes explicit unavailability. Repeated calls while waiting
        are no-ops, so a client retry never repeats prior inference.
        """
        if not all(ready(request) for request in self.progress().requested):
            return self.progress()
        if not self._planned:
            self._plan(read, provider)
        while len(self._results) < len(self.frames):
            frame = self.frames[len(self._results)]
            if self._pending_full is None:
                if frame.frame_id in self._group_starts:
                    self._break()
                    self._preview_fallback_streak = 0
                reason = self._preview_failures.get(frame.frame_id)
                if reason is None and frame.frame_id in self._singletons:
                    reason = "independent_group"
                if reason is None and self._preview_fallback_streak >= self._fallback_limit:
                    reason = "preview_fallback_limit"
                if reason is None:
                    spec = frame.preview_spec()
                    if spec is None:
                        reason = "preview_not_declared"
                    else:
                        try:
                            outcome = self._preview(frame, spec, read, provider, pipeline)
                            if isinstance(outcome, BatchFrameResult):
                                self._results.append(outcome)
                                self._preview_fallback_streak = 0
                                continue
                            reason = outcome
                        except Exception as exc:
                            logger.info("Preview escalation: %s", type(exc).__name__)
                            reason = "preview_analysis_failed"
                        self._preview_fallback_streak += 1
                self._break()
                self._pending_full = reason
                self._count("fallback_frames")

            request = self._request(frame, frame.full_spec())
            if not ready(request):
                return self.progress()
            try:
                result = self._full(frame, self._pending_full, read, provider, pipeline)
            except Exception as exc:
                result = self._failed(frame, exc, self._pending_full)
            self._results.append(result)
            self._pending_full = None
        return self.progress()
