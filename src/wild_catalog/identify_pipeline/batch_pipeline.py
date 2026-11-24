"""Independent execution reference for the batch and future burst engine."""

import hashlib
import logging

from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.representations import ImageAsset, RepresentationProvider
from wild_catalog.core.errors import WildCatalogError
from wild_catalog.core.types import GpsCoordinates
from wild_catalog.identify_pipeline.batch_models import (
    BatchFrameResult,
    BatchObject,
    FrameSpec,
    TaxonHypothesis,
)
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline

logger = logging.getLogger(__name__)


class IndependentBatchPipeline:
    def __init__(
        self, pipeline: IdentifyPipeline, provider: RepresentationProvider,
    ) -> None:
        self._pipeline = pipeline
        self._provider = provider

    def process_frame(self, frame: FrameSpec, content: bytes) -> BatchFrameResult:
        spec = frame.full_spec()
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
        )
        representation = None
        objects = ()
        try:
            representation = self._provider.full_quality(asset)
            width, height = representation.dimensions
            if spec.width is not None and (width, height) != (spec.width, spec.height):
                return self.failed(frame, "asset_dimensions_mismatch")

            gps = (
                GpsCoordinates(latitude=frame.gps.latitude, longitude=frame.gps.longitude)
                if frame.gps is not None
                else (None if frame.gps_absent else representation.gps_coordinates)
            )
            objects = self._pipeline.identify_pixels(
                representation.image, gps, common_name_language=frame.common_name_language,
            )
            results = tuple(
                BatchObject(
                    bounding_box=(
                        obj.bounding_box.xmin, obj.bounding_box.ymin,
                        obj.bounding_box.xmax, obj.bounding_box.ymax,
                    ),
                    predictions=tuple(
                        TaxonHypothesis(
                            confidence=p.confidence,
                            taxonomy=p.taxonomy,
                            common_names=p.taxonomy_common_names,
                            canonical_namespace=(
                                p.canonical_taxon.namespace if p.canonical_taxon else None
                            ),
                            canonical_taxon_id=(
                                p.canonical_taxon.accepted_id if p.canonical_taxon else None
                            ),
                        )
                        for p in obj.predictions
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
            return BatchFrameResult(
                frame_id=frame.frame_id,
                status=status,
                coordinate_space=representation.coordinate_space,
                width=width,
                height=height,
                objects=results,
            )
        except WildCatalogError as exc:
            return self.failed(frame, exc.code)
        except PreviewUnavailableError:
            return self.failed(frame, "representation_unavailable")
        except Exception as exc:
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
