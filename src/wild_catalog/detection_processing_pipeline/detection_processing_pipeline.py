from PIL import Image

from wild_catalog.core.types import Detection, GpsCoordinates
from wild_catalog.detection_processing_pipeline.prediction_name_normalizer import (
    PredictionNameNormalizer,
)
from wild_catalog.identify_pipeline.identified_object import IdentifiedObject
from wild_catalog.image_cropper.image_cropping import ImageCropper
from wild_catalog.logit_conditioning.logit_conditioner import LogitConditioner
from wild_catalog.range_data.species_range_prior_service import SpeciesRangePriorService
from wild_catalog.species_classifier.classifier_base import Classifier
from wild_catalog.taxonomy import TaxonomyService


class DetectionProcessingPipeline:
    def __init__(
        self,
        cropper: ImageCropper,
        classifier: Classifier,
        *,
        range_prior_service: SpeciesRangePriorService | None = None,
        logit_conditioner: LogitConditioner | None = None,
        taxonomy_service: TaxonomyService | None,
        name_normalizer: PredictionNameNormalizer | None = None,
    ) -> None:
        if taxonomy_service is None:
            raise ValueError("taxonomy_service is required.")

        self._cropper = cropper
        self._classifier = classifier
        self._range_prior_service = range_prior_service
        self._logit_conditioner = logit_conditioner
        self._taxonomy_service = taxonomy_service
        self._name_normalizer = name_normalizer or PredictionNameNormalizer()

    def geographic_prior_signature(
        self, gps_coordinates: GpsCoordinates | None,
    ) -> frozenset[int] | None:
        """Snapshot the effective range prior; None retains exact GPS gating."""
        if (
            gps_coordinates is None
            or self._range_prior_service is None
            or self._logit_conditioner is None
        ):
            return None
        return frozenset(self._range_prior_service.get_present_taxon_ids(gps_coordinates))

    def process(
        self,
        image: Image.Image,
        detection: Detection,
        gps_coordinates: GpsCoordinates | None = None,
        *,
        common_name_language: str = "en-US",
        geographic_prior_taxon_ids: frozenset[int] | None = None,
    ) -> IdentifiedObject:
        crop_result = self._cropper.crop(image, detection)
        predictions = tuple(
            self._predict(
                crop_result.cropped_image,
                gps_coordinates,
                geographic_prior_taxon_ids=geographic_prior_taxon_ids,
            )
        )
        predictions = self._taxonomy_service.enrich_predictions(
            predictions,
            common_name_language=common_name_language,
        )
        predictions = self._name_normalizer.normalize_predictions(predictions)

        return IdentifiedObject(
            crop_result.original_box,
            crop_result.box_with_margin,
            predictions,
            crop_result.cropped_image,
        )

    def _predict(
        self,
        cropped_image: Image.Image,
        gps_coordinates: GpsCoordinates | None,
        *,
        geographic_prior_taxon_ids: frozenset[int] | None = None,
    ):
        if gps_coordinates is None or self._range_prior_service is None:
            return self._classifier.classify(cropped_image)

        if self._logit_conditioner is None:
            return self._classifier.classify(cropped_image)

        raw_output = self._classifier.classify_raw(cropped_image)
        if geographic_prior_taxon_ids is None:
            prior_mask = self._range_prior_service.generate_prior_mask(
                gps_coordinates, raw_output.class_index,
            )
        else:
            prior_mask = self._range_prior_service.generate_prior_mask(
                gps_coordinates, raw_output.class_index,
                present_taxon_ids=geographic_prior_taxon_ids,
            )

        return self._logit_conditioner.apply_geographic_prior(
            raw_output,
            prior_mask,
        )[0]
