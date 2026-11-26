"""Bounded preview-first sequence execution, independent of HTTP session storage."""

import hashlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from math import isfinite

from PIL import Image

from wild_catalog.burst.crop_quality import crop_detail
from wild_catalog.burst.evidence import EvidenceContext, EvidencePolicy, confident_taxon
from wild_catalog.burst.grouping import GroupingPolicy, group_frames
from wild_catalog.burst.keyframes import KeyframePolicy, select_keyframes
from wild_catalog.burst.previews import PreviewFeatures, describe_preview
from wild_catalog.burst.review_regions import ReviewRegions
from wild_catalog.burst.selective_classification import SelectiveClassifier, SubjectIdentification
from wild_catalog.burst.tracking import SubjectTracker, TrackingPolicy
from wild_catalog.burst.verification import VerificationPolicy, VerifiedFrame, verify_frame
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
from wild_catalog.identify_pipeline.review_images import ReviewImageSink

logger = logging.getLogger(__name__)
AssetReader = Callable[[AssetRequest], bytes | None]
AssetReady = Callable[[AssetRequest], bool]
DetectionEvidenceSink = Callable[[dict[str, object], Image.Image], None]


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


class AssetRetryRequiredError(Exception):
    """Transport needs a replacement asset before inference can continue."""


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
        review_sink: ReviewImageSink | None = None,
        review_regions: ReviewRegions | None = None,
        min_detection_confidence: float = 0.0,
        min_crop_detail: float = 0.0,
        evidence_sink: DetectionEvidenceSink | None = None,
    ) -> None:
        self.frames = tuple(frames)
        self._review_sink = review_sink
        self._evidence_sink = evidence_sink
        self._review_regions = review_regions
        if not isfinite(min_detection_confidence) or not 0 <= min_detection_confidence <= 1:
            raise ValueError("Invalid detector confidence floor")
        self._min_detection_confidence = min_detection_confidence
        if not isfinite(min_crop_detail) or not 0 <= min_crop_detail <= 1:
            raise ValueError("Invalid crop detail floor")
        self._min_crop_detail = min_crop_detail
        self._features: dict[str, PreviewFeatures] = {}
        self._grouping = grouping or GroupingPolicy()
        self._keyframes = keyframes or KeyframePolicy()
        self._verification = verification or VerificationPolicy()
        self._evidence = evidence or EvidencePolicy()
        self._tracker = SubjectTracker(tracking)
        # Independent geometry-only associations for consecutive RAW fallbacks.
        # Never use these to inherit classifier predictions.
        self._review_tracker = SubjectTracker(tracking)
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
        self._pending_render = False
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
            spec = frame.rendered_spec() if self._pending_render else frame.full_spec()
            assert spec is not None
            requested = (self._request(frame, spec),)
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
            read_source_metadata=False,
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
    def _gps(frame: FrameSpec) -> GpsCoordinates | None:
        if frame.gps is not None:
            return GpsCoordinates(frame.gps.latitude, frame.gps.longitude)
        return None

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
            except AssetRetryRequiredError:
                raise
            except Exception as exc:
                logger.info("Preview planning failed: %s", type(exc).__name__)
                self._preview_failures[frame.frame_id] = "preview_unavailable"

        self._features = features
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
                representation.image, detection, self._gps(frame),
                common_name_language=frame.common_name_language,
            )
        else:
            result = pipeline.classify_detection(
                representation.image, detection, self._gps(frame),
                common_name_language=frame.common_name_language,
                geographic_prior_taxon_ids=geographic_prior_taxon_ids,
            )
        try:
            predictions = tuple(result.predictions)
            if self._evidence_sink is not None:
                box = detection.box
                self._evidence_sink({
                    "kind": "classification",
                    "frame_id": frame.frame_id,
                    "coordinate_space": representation.coordinate_space,
                    "bounding_box": [box.xmin, box.ymin, box.xmax, box.ymax],
                    "predictions": [
                        TaxonHypothesis.from_prediction(item).model_dump(mode="json")
                        for item in predictions
                    ],
                }, representation.image)
            return predictions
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
            predictions=tuple(TaxonHypothesis.from_prediction(p) for p in item.predictions),
            track_id=track_id,
            detection_confidence=item.detection.confidence,
            identification_provenance=item.provenance,
            evidence_frame_ids=item.evidence_frame_ids,
            conflict_evidence_frame_ids=item.conflict_evidence_frame_ids,
            review_required=item.review_required,
            reason=item.reason,
        )

    def _result(
        self,
        frame: FrameSpec,
        representation: ImageRepresentation,
        objects: tuple[BatchObject, ...],
        fallback: str | None = None,
        *,
        verified: VerifiedFrame,
        suppressed_low_confidence: int = 0,
        suppressed_low_detail: int = 0,
    ) -> BatchFrameResult:
        if self._review_regions is not None and not self._pending_render:
            groups = self._review_regions.advance(
                frame, self._features.get(frame.frame_id),
                representation.coordinate_space, verified.subjects,
                dimensions=verified.dimensions,
                track_ids=tuple(obj.track_id for obj in objects),
            )
            objects = tuple(
                obj.model_copy(update={"review_group_id": group})
                for obj, group in zip(objects, groups, strict=True)
            )
        width, height = representation.dimensions
        status = "no_detection"
        if objects:
            status = "uncertain" if any(obj.review_required for obj in objects) else "identified"
        result = BatchFrameResult(
            frame_id=frame.frame_id,
            status=status,
            coordinate_space=representation.coordinate_space,
            width=width,
            height=height,
            objects=objects,
            fallback_reason=fallback,
            suppressed_detections=suppressed_low_confidence + suppressed_low_detail,
            suppressed_low_confidence=suppressed_low_confidence,
            suppressed_low_detail=suppressed_low_detail,
            review_group_boundary=(
                self._review_regions.last_boundary if self._review_regions is not None else None
            ),
        )
        if self._review_sink is not None:
            self._review_sink(result, representation.image)
        return result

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

    def _filter_detections(
        self, image: Image.Image, detections: Sequence[Detection],
        *, frame: FrameSpec, representation: ImageRepresentation,
    ) -> tuple[list[Detection], int, int]:
        kept = []
        evidence = []
        low_confidence = low_detail = 0
        for item in detections:
            # Keep malformed geometry for explicit verification rather than
            # silently masking an invalid detector result.
            box = item.box
            valid = (
                0 <= box.xmin < box.xmax <= image.width
                and 0 <= box.ymin < box.ymax <= image.height
            )
            confidence_failed = valid and item.confidence < self._min_detection_confidence
            score = None
            if valid and (
                self._evidence_sink is not None
                or (not confidence_failed and self._min_crop_detail > 0)
            ):
                score = crop_detail(image, box)
            detail_failed = score is not None and score < self._min_crop_detail
            if self._evidence_sink is not None:
                evidence.append({
                    "bounding_box": [box.xmin, box.ymin, box.xmax, box.ymax],
                    "class_id": item.class_id,
                    "label": item.label,
                    "confidence": item.confidence,
                    "crop_detail": score,
                    "valid_geometry": valid,
                    "confidence_failed": confidence_failed,
                    "detail_failed": detail_failed,
                    "disposition": (
                        "confidence" if confidence_failed else "detail" if detail_failed
                        else "retained"
                    ),
                })
            if confidence_failed:
                low_confidence += 1
            elif detail_failed:
                low_detail += 1
            else:
                kept.append(item)
        if self._evidence_sink is not None:
            self._evidence_sink({
                "kind": "detection",
                "frame_id": frame.frame_id,
                "coordinate_space": representation.coordinate_space,
                "width": image.width,
                "height": image.height,
                "detections": evidence,
            }, image)
        return kept, low_confidence, low_detail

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
            detections, low_confidence, low_detail = self._filter_detections(
                representation.image, pipeline.detect_pixels(representation.image),
                frame=frame, representation=representation,
            )
            # Never discard a preview candidate definitively. Recheck all
            # detections against the full representation, even in mixed frames.
            if low_confidence or low_detail:
                return "preview_detection_filter"
            verified = verify_frame(
                frame.frame_id, representation.image, detections,
                is_preview=True, policy=self._verification,
            )
            if verified.requires_full_quality:
                return verified.reasons[0]
            tracked = self._tracker.advance(verified)
            gps = self._gps(frame)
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
            # These are verified detector associations, regardless of taxonomic
            # disagreement. They authorize human review only.
            reusable = {
                assignment.observation.detection
                for assignment in tracked.assignments
                if assignment.observation.reusable and not tracked.requires_independent
            }
            objects = tuple(
                obj.model_copy(update={"review_track_id": obj.track_id})
                if item.detection in reusable and not obj.geometry_clipped else obj
                for item, obj in zip(result.subjects, objects, strict=True)
            )
            self._count("reused_classifier_inputs", result.reused_inputs)
            return self._result(
                frame, representation, objects, verified=verified,
            )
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
        spec = frame.rendered_spec() if self._pending_render else frame.full_spec()
        assert spec is not None
        try:
            representation = self._load(frame, spec, read, provider)
        except AssetRetryRequiredError:
            raise
        except Exception as exc:
            if not self._pending_render and frame.rendered_spec() is not None:
                raise AssetUnavailableError("source_decode_failed") from exc
            raise
        try:
            self._count("detector_inputs")
            detections, low_confidence, low_detail = self._filter_detections(
                representation.image, pipeline.detect_pixels(representation.image),
                frame=frame, representation=representation,
            )
            verified = verify_frame(
                frame.frame_id, representation.image, detections,
                is_preview=False, policy=self._verification,
            )
            partial_geometry = "invalid_geometry" in verified.reasons
            if partial_geometry and not verified.subjects:
                raise AssetUnavailableError("invalid_geometry")
            review_ids: dict[Detection, str] = {}
            if not self._pending_render and frame.frame_id not in self._singletons:
                tracked = self._review_tracker.advance(verified)
                if not tracked.requires_independent:
                    review_ids = {
                        assignment.observation.detection: (
                            f"{self._prefix}:review:{assignment.track_id}"
                        )
                        for assignment in tracked.assignments
                        if assignment.observation.reusable
                    }
            else:
                self._review_tracker.break_sequence()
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
                obj = self._object(
                    item, independent=True, geometry_clipped=observation.geometry_clipped,
                )
                if review_id := review_ids.get(observation.detection):
                    obj = obj.model_copy(update={"review_track_id": review_id})
                objects.append(obj)
            return self._result(
                frame, representation, tuple(objects), reason, verified=verified,
                suppressed_low_confidence=low_confidence,
                suppressed_low_detail=low_detail,
            )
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
                    self._review_tracker.break_sequence()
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
                                self._review_tracker.break_sequence()
                                self._preview_fallback_streak = 0
                                continue
                            reason = outcome
                        except AssetRetryRequiredError:
                            raise
                        except Exception as exc:
                            logger.info("Preview escalation: %s", type(exc).__name__)
                            reason = "preview_analysis_failed"
                        self._preview_fallback_streak += 1
                self._break()
                self._pending_full = reason
                self._count("fallback_frames")

            spec = frame.rendered_spec() if self._pending_render else frame.full_spec()
            assert spec is not None
            request = self._request(frame, spec)
            if not ready(request):
                return self.progress()
            try:
                result = self._full(frame, self._pending_full, read, provider, pipeline)
            except AssetRetryRequiredError:
                raise
            except Exception as exc:
                self._review_tracker.break_sequence()
                if self._review_regions is not None:
                    self._review_regions.break_sequence()
                if (
                    not self._pending_render and frame.rendered_spec() is not None
                    and isinstance(exc, AssetUnavailableError)
                    and str(exc) == "source_decode_failed"
                ):
                    self._pending_render = True
                    self._pending_full = "lightroom_render"
                    return self.progress()
                result = self._failed(frame, exc, self._pending_full)
            self._results.append(result)
            self._pending_full = None
            if self._pending_render:
                self._break()
                self._review_tracker.break_sequence()
                if self._review_regions is not None:
                    self._review_regions.break_sequence()
            self._pending_render = False
        return self.progress()
