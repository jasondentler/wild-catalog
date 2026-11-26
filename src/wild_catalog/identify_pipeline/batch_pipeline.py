"""Independent execution reference for the batch and future burst engine."""

import hashlib
import logging

from wild_catalog.burst.crop_quality import crop_detail
from wild_catalog.burst.pipeline import DetectionEvidenceSink
from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.representations import ImageAsset, RepresentationProvider
from wild_catalog.core.errors import WildCatalogError
from wild_catalog.core.types import GpsCoordinates
from wild_catalog.identify_pipeline.batch_models import (
    BatchFrameResult,
    BatchObject,
    FrameSpec,
    RepresentationSpec,
    TaxonHypothesis,
)
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline
from wild_catalog.identify_pipeline.review_images import ReviewImageSink

logger = logging.getLogger(__name__)


class IndependentBatchPipeline:
    def __init__(
        self, pipeline: IdentifyPipeline, provider: RepresentationProvider,
        review_sink: ReviewImageSink | None = None,
        evidence_sink: DetectionEvidenceSink | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._provider = provider
        self._review_sink = review_sink
        self._evidence_sink = evidence_sink

    def process_frame(
        self, frame: FrameSpec, content: bytes, *, spec: RepresentationSpec | None = None,
    ) -> BatchFrameResult:
        spec = spec or frame.full_spec()
        if spec.byte_count is not None and spec.byte_count != len(content):
            return self.failed(frame, "asset_size_mismatch")
        if spec.sha256 is not None and hashlib.sha256(content).hexdigest() != spec.sha256:
            return self.failed(frame, "asset_digest_mismatch")

        asset = ImageAsset(
            source_id=frame.source_id,
            representation_id=spec.representation_id,
            filename=spec.filename,
            content=content,
            develop_id=frame.develop_id,
            read_source_metadata=False,
        )
        representation = None
        objects = ()
        decoding = True
        try:
            representation = self._provider.full_quality(asset)
            decoding = False
            width, height = representation.dimensions
            if spec.width is not None and (width, height) != (spec.width, spec.height):
                return self.failed(frame, "asset_dimensions_mismatch")

            gps = (
                GpsCoordinates(latitude=frame.gps.latitude, longitude=frame.gps.longitude)
                if frame.gps is not None
                else None
            )
            if self._evidence_sink is None:
                objects = self._pipeline.identify_pixels(
                    representation.image, gps, common_name_language=frame.common_name_language,
                )
            else:
                detections = self._pipeline.detect_pixels(representation.image)
                evidence = []
                for detection in detections:
                    box = detection.box
                    valid = 0 <= box.xmin < box.xmax <= width and 0 <= box.ymin < box.ymax <= height
                    evidence.append({
                        "bounding_box": [box.xmin, box.ymin, box.xmax, box.ymax],
                        "class_id": detection.class_id,
                        "label": detection.label,
                        "confidence": detection.confidence,
                        "crop_detail": crop_detail(representation.image, box),
                        "valid_geometry": valid,
                        "confidence_failed": False,
                        "detail_failed": False,
                        "disposition": "retained",
                    })
                self._evidence_sink({
                    "kind": "detection", "frame_id": frame.frame_id,
                    "coordinate_space": representation.coordinate_space,
                    "width": width, "height": height, "detections": evidence,
                }, representation.image)
                for detection in detections:
                    obj = self._pipeline.classify_detection(
                        representation.image, detection, gps,
                        common_name_language=frame.common_name_language,
                    )
                    objects += (obj,)
                    box = detection.box
                    self._evidence_sink({
                        "kind": "classification", "frame_id": frame.frame_id,
                        "coordinate_space": representation.coordinate_space,
                        "bounding_box": [box.xmin, box.ymin, box.xmax, box.ymax],
                        "predictions": [
                            TaxonHypothesis.from_prediction(item).model_dump(mode="json")
                            for item in obj.predictions
                        ],
                    }, representation.image)
            results = tuple(
                BatchObject(
                    bounding_box=(
                        obj.bounding_box.xmin, obj.bounding_box.ymin,
                        obj.bounding_box.xmax, obj.bounding_box.ymax,
                    ),
                    predictions=tuple(TaxonHypothesis.from_prediction(p) for p in obj.predictions),
                    review_required=(
                        not obj.predictions or obj.predictions[0].canonical_taxon is None
                    ),
                )
                for obj in objects
            )
            status = "no_detection"
            if results:
                status = (
                    "identified"
                    if all(
                        obj.predictions and obj.predictions[0].canonical_taxon_id is not None
                        for obj in results
                    )
                    else "uncertain"
                )
            result = BatchFrameResult(
                frame_id=frame.frame_id,
                status=status,
                coordinate_space=representation.coordinate_space,
                width=width,
                height=height,
                objects=results,
                fallback_reason="lightroom_render" if spec.role == "rendered" else None,
            )
            if self._review_sink is not None:
                self._review_sink(result, representation.image)
            return result
        except WildCatalogError as exc:
            return self.failed(frame, exc.code)
        except PreviewUnavailableError:
            return self.failed(frame, "representation_unavailable")
        except Exception as exc:
            if decoding and spec.role == "full" and frame.rendered_spec() is not None:
                return self.failed(frame, "source_decode_failed")
            # Do not leak paths, image metadata, or exception strings into results.
            # Partial failure remains explicit instead of becoming a false negative.
            logger.error("Independent batch frame failed: %s", type(exc).__name__)
            return self.failed(frame, "internal_server_error")
        finally:
            for obj in objects:
                if obj.cropped_image is not None:
                    obj.cropped_image.close()
            if representation is not None:
                representation.image.close()

    @staticmethod
    def failed(frame: FrameSpec, code: str) -> BatchFrameResult:
        return BatchFrameResult(frame_id=frame.frame_id, status="failed", error_code=code)
