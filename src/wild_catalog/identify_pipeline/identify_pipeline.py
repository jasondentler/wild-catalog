from collections.abc import AsyncGenerator
from io import BytesIO

from PIL import Image

from wild_catalog.conversion.service import ImageConversionService
from wild_catalog.core.settings import Settings
from wild_catalog.core.types import Detection, GpsCoordinates
from wild_catalog.deduplicate_detections.detection_deduplicator import DetectionDeduplicator
from wild_catalog.detection_processing_pipeline.detection_processing_pipeline import (
    DetectionProcessingPipeline,
)
from wild_catalog.identify_pipeline.identify_command import IdentifyCommand
from wild_catalog.identify_pipeline.identify_result import IdentifiedObject, IdentifyResult
from wild_catalog.identify_pipeline.noop_wildlife_detector import NoopWildlifeDetector
from wild_catalog.wildlife_detection.detector import Detector


class IdentifyPipeline:
    def __init__(
        self,
        settings: Settings,
        conversion: ImageConversionService,
        wildlife_detector: Detector | None = None,
        *,
        detection_deduplicator: DetectionDeduplicator,
        detection_processing_pipeline: DetectionProcessingPipeline,
    ):
        self._settings = settings
        self._conversion = conversion
        self._wildlife_detector = wildlife_detector or NoopWildlifeDetector()
        self._detection_deduplicator = detection_deduplicator
        self._detection_processing_pipeline = detection_processing_pipeline

    async def execute(
        self,
        command: IdentifyCommand,
        image_stream: AsyncGenerator[bytes],
    ) -> IdentifyResult:
        image_bytes = bytearray()
        async for chunk in image_stream:
            image_bytes.extend(chunk)

        converted = self._conversion.process_and_extract_metadata(
            image_file=BytesIO(bytes(image_bytes)),
            original_filename=command.original_filename,
            gps_coordinates_override=(
                command.exif_override.gps_coordinates if command.exif_override is not None else None
            ),
            captured_at_override=(
                command.exif_override.captured_at if command.exif_override is not None else None
            ),
        )

        normalized_image = getattr(converted, "image", converted)
        gps_coordinates = getattr(converted, "gps_coordinates", None)
        captured_at = getattr(converted, "captured_at", None)
        original_filename = getattr(converted, "original_filename", None)
        identified_objects = self.identify_pixels(
            normalized_image,
            gps_coordinates,
            common_name_language=command.common_name_language,
        )

        return IdentifyResult(
            objects=identified_objects,
            original_filename=original_filename,
            captured_at=captured_at,
            gps_coordinates=gps_coordinates,
            return_detected_images=command.return_detected_images,
        )

    def detect_pixels(self, image: Image.Image) -> list[Detection]:
        """Localize current-frame subjects without invoking classification."""
        detections = self._wildlife_detector.detect(image)
        return self._detection_deduplicator.deduplicate(detections)

    def geographic_prior_signature(
        self, gps_coordinates: GpsCoordinates | None,
    ) -> frozenset[int] | None:
        return self._detection_processing_pipeline.geographic_prior_signature(gps_coordinates)

    def classify_detection(
        self,
        image: Image.Image,
        detection: Detection,
        gps_coordinates: GpsCoordinates | None = None,
        *,
        common_name_language: str = "en-US",
        geographic_prior_taxon_ids: frozenset[int] | None = None,
    ) -> IdentifiedObject:
        """Classify an existing detection without invoking the detector again."""
        if geographic_prior_taxon_ids is not None:
            return self._detection_processing_pipeline.process(
                image, detection, gps_coordinates,
                common_name_language=common_name_language,
                geographic_prior_taxon_ids=geographic_prior_taxon_ids,
            )
        return self._detection_processing_pipeline.process(
            image, detection, gps_coordinates,
            common_name_language=common_name_language,
        )

    def identify_pixels(
        self,
        image: Image.Image,
        gps_coordinates: GpsCoordinates | None = None,
        *,
        common_name_language: str = "en-US",
    ) -> tuple[IdentifiedObject, ...]:
        """Identify objects in already-resolved pixels without decoding a second time."""
        deduplicated = self.detect_pixels(image)
        return tuple(
            self.classify_detection(
                image, detection, gps_coordinates,
                common_name_language=common_name_language,
            )
            for detection in deduplicated
        )
