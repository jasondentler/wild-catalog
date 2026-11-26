from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from wild_catalog.burst.evidence import EvidencePolicy
from wild_catalog.burst.pipeline import BurstWindow
from wild_catalog.burst.review_regions import ReviewRegions
from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.representations import ImageRepresentation, RepresentationProvider
from wild_catalog.core.settings import Settings
from wild_catalog.core.types import BoundingBox, Detection, GpsCoordinates
from wild_catalog.identify_pipeline.batch_models import FrameSpec
from wild_catalog.identify_pipeline.identified_object import IdentifiedObject
from wild_catalog.identify_pipeline.prediction import CanonicalTaxon, Prediction

START = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
BIRD = Detection(BoundingBox(100, 100, 240, 240), 0.95, 0)
NEW = Detection(BoundingBox(500, 500, 640, 640), 0.95, 0)


def frame(index, **overrides):
    payload = {
        "frame_id": f"f{index}",
        "source_id": f"s{index}",
        "camera_id": "camera",
        "session_id": "session",
        "captured_at": START + timedelta(milliseconds=100 * index),
        "fractional_digits": 3,
        "gps_absent": True,
        "representations": [
            {"representation_id": "preview", "role": "preview", "filename": "preview.jpg"},
            {"representation_id": "full", "role": "full", "filename": "source.ARW"},
        ],
    }
    payload.update(overrides)
    return FrameSpec.model_validate(payload)


class Assets:
    def __init__(self, frames, values=b"bird"):
        self.data = {(item.frame_id, "preview"): values for item in frames}

    def ready(self, request):
        return (request.frame_id, request.representation_id) in self.data

    def read(self, request):
        return self.data[(request.frame_id, request.representation_id)]


class Provider:
    def __init__(self):
        self.calls = []

    def _image(self, asset, kind):
        self.calls.append((asset.source_id, kind))
        if asset.content == b"bad":
            raise PreviewUnavailableError("invalid")
        image = Image.new("RGB", (800, 800), "gray")
        image.info["fixture"] = asset.content
        if asset.content != b"empty":
            draw = ImageDraw.Draw(image)
            subjects = [BIRD, NEW] if asset.content == b"new" else [BIRD]
            for detection in subjects:
                box = detection.box
                draw.rectangle((box.xmin, box.ymin, box.xmax - 1, box.ymax - 1), fill="black")
                draw.rectangle(
                    (box.xmin, box.ymin, box.xmin + box.width // 2, box.ymax - 1),
                    fill="white",
                )
        return ImageRepresentation(
            asset.source_id, asset.representation_id, asset.develop_id, kind,
            image, GpsCoordinates(12, 34),
        )

    def supplied_preview(self, asset):
        return self._image(asset, "supplied_preview")

    def full_quality(self, asset):
        return self._image(asset, "full_quality")


class Pipeline:
    def __init__(self, taxa=None):
        self.detect_calls = []
        self.classify_calls = []
        self.taxa = iter(taxa) if taxa is not None else None

    def detect_pixels(self, image):
        fixture = image.info["fixture"]
        self.detect_calls.append(fixture)
        if fixture == b"empty":
            return []
        return [BIRD, NEW] if fixture == b"new" else [BIRD]

    def classify_detection(self, image, detection, gps, *, common_name_language):
        self.classify_calls.append((detection, gps, common_name_language))
        taxon = next(self.taxa) if self.taxa is not None else 42
        predictions = (
            Prediction(
                confidence=0.95 if taxon is not None else 0.55,
                canonical_taxon=CanonicalTaxon("inaturalist", taxon) if taxon else None,
            ),
            Prediction(confidence=0.05, canonical_taxon=CanonicalTaxon("inaturalist", 99)),
        )
        return IdentifiedObject(detection.box, detection.box, predictions)


def advance(window, assets, provider, pipeline):
    return window.advance(assets.read, assets.ready, provider, pipeline)


def test_redundant_burst_uses_only_previews_and_one_classifier_input():
    frames = [frame(i) for i in range(8)]
    window = BurstWindow(frames)
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assert [item.role for item in window.progress().requested] == ["preview"] * 8
    result = advance(window, assets, provider, pipeline)
    assert result.completed
    assert [item.frame_id for item in result.results] == [item.frame_id for item in frames]
    assert result.metrics.detector_inputs == 8
    assert result.metrics.classifier_inputs == 1
    assert result.metrics.reused_classifier_inputs == 7
    assert result.metrics.full_decode_attempts == 0
    assert len(pipeline.classify_calls) == 1
    assert all(item.status == "identified" for item in result.results)
    objects = [item.objects[0] for item in result.results]
    assert len({item.track_id for item in objects}) == 1
    assert objects[0].identification_provenance == "direct"
    assert all(item.identification_provenance == "propagated" for item in objects[1:])
    assert all(item.evidence_frame_ids == ("f0",) for item in objects)
    assert advance(window, assets, provider, pipeline) == result


def test_new_subject_is_classified_and_uses_its_current_geometry():
    frames = [frame(i) for i in range(3)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f1", "preview")] = b"new"
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    first, second, third = result.results
    assert len(first.objects) == len(third.objects) == 1
    assert len(second.objects) == 2
    new = second.objects[1]
    assert new.identification_provenance == "direct"
    assert new.evidence_frame_ids == ("f1",)
    assert new.bounding_box == (500, 500, 640, 640)
    assert new.track_id != first.objects[0].track_id
    assert result.metrics.full_decode_attempts == 0


def test_empty_preview_escalates_and_resume_never_repeats_inference():
    frames = [frame(i) for i in range(3)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f1", "preview")] = b"empty"
    window = BurstWindow(frames)
    pending = advance(window, assets, provider, pipeline)
    assert not pending.completed
    assert len(pending.results) == 1
    assert [(r.frame_id, r.role) for r in pending.requested] == [("f1", "full")]
    assert pending.metrics.detector_inputs == 2
    assert advance(window, assets, provider, pipeline) == pending
    assets.data[("f1", "full")] = b"bird"
    completed = advance(window, assets, provider, pipeline)
    assert completed.completed
    assert completed.metrics.detector_inputs == 4
    assert completed.metrics.full_decode_attempts == 1
    assert completed.results[1].fallback_reason == "empty_preview"
    assert completed.results[1].status == "identified"
    assert completed.results[2].objects[0].identification_provenance == "direct"


def test_unavailable_preview_and_full_result_in_explicit_failure():
    frames = [frame(0), frame(1)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f0", "preview")] = None
    assets.data[("f0", "full")] = None
    assets.data[("f1", "full")] = b"bird"
    completed = advance(BurstWindow(frames), assets, provider, pipeline)
    assert completed.completed
    assert completed.results[0].status == "failed"
    assert completed.results[0].error_code == "representation_unavailable"
    assert completed.results[1].fallback_reason == "independent_group"
    assert completed.metrics.detector_inputs == 1


def test_unknown_gps_uses_full_asset_without_reading_source_metadata():
    frames = [frame(0, gps_absent=False)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    window = BurstWindow(frames)
    assert window.progress().requested == ()
    pending = advance(window, assets, provider, pipeline)
    assert pending.requested[0].role == "full"
    assets.data[("f0", "full")] = b"bird"
    result = advance(window, assets, provider, pipeline)
    assert result.completed
    assert result.results[0].fallback_reason == "gps_context_unknown"
    assert pipeline.classify_calls[0][1] is None
    assert result.metrics.preview_decode_attempts == 0


def test_explicit_gps_absence_is_not_overridden_by_preview_metadata():
    frames = [frame(0), frame(1)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    assert pipeline.classify_calls[0][1] is None


def test_uncertain_preview_escalates_only_once():
    frames = [frame(0), frame(1)]
    assets, provider = Assets(frames), Provider()
    pipeline = Pipeline([None, 42, 42])
    window = BurstWindow(frames)
    pending = advance(window, assets, provider, pipeline)
    assert pending.requested[0].frame_id == "f0"
    assert pending.requested[0].role == "full"
    assert pending.metrics.classifier_inputs == 1
    assert advance(window, assets, provider, pipeline) == pending
    assets.data[("f0", "full")] = b"bird"
    result = advance(window, assets, provider, pipeline)
    assert result.completed
    assert result.results[0].fallback_reason == "uncertain_preview_identification"
    assert result.metrics.classifier_inputs == 3


def test_conflicting_direct_observation_flags_prior_track_members():
    frames = [frame(i) for i in range(3)]
    assets, provider = Assets(frames), Provider()
    pipeline = Pipeline([42, 43])
    window = BurstWindow(frames, evidence=EvidencePolicy(max_reused_frames=1))
    result = advance(window, assets, provider, pipeline)
    assert result.completed
    assert result.metrics.classifier_inputs == 2
    assert result.metrics.reused_classifier_inputs == 1
    assert all(item.status == "uncertain" for item in result.results)
    assert all(item.objects[0].review_required for item in result.results)
    assert all(
        item.objects[0].conflict_evidence_frame_ids == ("f0", "f2")
        for item in result.results
    )


def test_incomplete_initial_inputs_do_not_decode():
    frames = [frame(0), frame(1)]
    window = BurstWindow(frames)
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    del assets.data[("f1", "preview")]
    initial = window.progress()
    assert advance(window, assets, provider, pipeline) == initial
    assert not provider.calls
    assert not pipeline.detect_calls


def test_corrupt_preview_falls_back_and_bad_full_is_failed():
    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames, b"bad"), Provider(), Pipeline()
    assets.data[("f0", "full")] = b"bad"
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    assert result.results[0].status == "failed"
    assert result.results[0].fallback_reason == "preview_unavailable"
    assert not pipeline.detect_calls

def test_full_fallback_preserves_clipped_and_valid_objects():
    class OverflowPipeline(Pipeline):
        def detect_pixels(self, image):
            return [BIRD, Detection(BoundingBox(-1, 3, 799, 802), 0.95, 0)]

    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames), Provider(), OverflowPipeline()
    assets.data[("f0", "full")] = b"bird"
    result = advance(BurstWindow(frames), assets, provider, pipeline).results[0]
    assert result.status == "uncertain"
    assert len(result.objects) == 2
    assert result.objects[1].bounding_box == (0, 3, 799, 800)
    assert result.objects[1].reason == "full_quality_clipped_geometry"
    assert result.objects[1].review_required
    assert all(obj.identification_provenance == "direct" for obj in result.objects)


@pytest.mark.parametrize("include_valid", [True, False])
def test_full_fallback_unrecoverable_geometry_is_not_silent(include_valid):
    class InvalidPipeline(Pipeline):
        def detect_pixels(self, image):
            invalid = Detection(BoundingBox(810, 810, 900, 900), 0.95, 0)
            return [BIRD, invalid] if include_valid else [invalid]

    frames = [frame(0)]
    assets = Assets(frames)
    assets.data[("f0", "full")] = b"bird"
    result = advance(BurstWindow(frames), assets, Provider(), InvalidPipeline()).results[0]
    if include_valid:
        assert result.status == "uncertain"
        assert len(result.objects) == 1
        assert result.objects[0].review_required
        assert result.objects[0].reason == "full_quality_partial_geometry"
    else:
        assert result.status == "failed"
        assert result.error_code == "invalid_geometry"


def test_repeated_preview_fallback_skips_remaining_group_and_resets():
    frames = [
        frame(0), frame(1), frame(2), frame(3),
        frame(4, camera_id="other"), frame(5, camera_id="other"),
    ]
    assets, provider = Assets(frames), Provider()
    # The first two previews are uncertain; their full-quality analysis is valid.
    # Next group must independently test previews again rather than inherit the bypass.
    pipeline = Pipeline([None, 42, None, 42, 42, 42, 42])
    for item in frames:
        assets.data[(item.frame_id, "full")] = b"bird"
    window = BurstWindow(frames)
    result = advance(window, assets, provider, pipeline)
    assert result.completed
    assert [item.fallback_reason for item in result.results] == [
        "uncertain_preview_identification", "uncertain_preview_identification",
        "preview_fallback_limit", "preview_fallback_limit", None, None,
    ]
    assert result.metrics.detector_inputs == 8
    assert result.metrics.classifier_inputs == 7
    assert result.metrics.full_decode_attempts == 4
    assert result.metrics.reused_classifier_inputs == 1


def test_preview_success_resets_consecutive_fallback_count():
    frames = [frame(i) for i in range(4)]
    assets = Assets(frames)
    for item in frames:
        assets.data[(item.frame_id, "full")] = b"bird"
    pipeline = Pipeline([None, 42, 42, None, 42, 42])
    window = BurstWindow(frames, evidence=EvidencePolicy(max_reused_frames=0))
    result = advance(window, assets, Provider(), pipeline)
    assert result.completed
    assert result.metrics.full_decode_attempts == 2
    assert all(item.fallback_reason != "preview_fallback_limit" for item in result.results)


def test_fallback_limit_must_be_positive():
    with pytest.raises(ValueError, match="fallback limit"):
        BurstWindow([frame(0)], max_consecutive_preview_fallbacks=0)

def test_minor_preview_overflow_is_reported_and_does_not_force_raw():
    class OverflowPipeline(Pipeline):
        def detect_pixels(self, image):
            return [Detection(BoundingBox(-1, 3, 799, 802), 0.95, 0)]

    frames = [frame(0), frame(1)]
    assets, provider, pipeline = Assets(frames), Provider(), OverflowPipeline()
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    assert result.metrics.full_decode_attempts == 0
    assert all(row.objects[0].geometry_clipped for row in result.results)
    assert all(row.objects[0].bounding_box == (0, 3, 799, 800) for row in result.results)

def test_reduced_jpeg_planning_does_not_reduce_inference_geometry():
    class FullResolutionPipeline(Pipeline):
        def detect_pixels(self, image):
            assert image.size == (2048, 2048)
            self.detect_calls.append(image.size)
            return [BIRD]

    with Image.new("RGB", (2048, 2048), "gray") as image, BytesIO() as stream:
        draw = ImageDraw.Draw(image)
        draw.rectangle((100, 100, 239, 239), fill="black")
        draw.rectangle((100, 100, 169, 239), fill="white")
        image.save(stream, "JPEG")
        encoded = stream.getvalue()
    frames = [frame(0), frame(1)]
    assets = Assets(frames, encoded)
    pipeline = FullResolutionPipeline()
    result = advance(BurstWindow(frames), assets, RepresentationProvider(Settings()), pipeline)
    assert result.completed
    assert result.metrics.preview_decode_attempts == 4
    assert result.metrics.reduced_preview_decodes == 2
    assert result.metrics.full_decode_attempts == 0
    assert result.metrics.detector_inputs == 2
    assert all(row.width == row.height == 2048 for row in result.results)
    assert all(row.objects[0].bounding_box == (100, 100, 240, 240) for row in result.results)

@pytest.mark.parametrize("same_prior", [True, False])
def test_gps_change_reuses_only_equivalent_range_prior(same_prior):
    class PriorPipeline(Pipeline):
        def __init__(self):
            super().__init__()
            self.snapshots = []

        def geographic_prior_signature(self, gps):
            return frozenset({42 if same_prior or gps.latitude == 29.0 else 43})

        def classify_detection(
            self, image, detection, gps, *, common_name_language,
            geographic_prior_taxon_ids=None,
        ):
            self.snapshots.append(geographic_prior_taxon_ids)
            return super().classify_detection(
                image, detection, gps, common_name_language=common_name_language,
            )

    frames = [
        frame(0, gps_absent=False, gps={"latitude": 29.0, "longitude": -95.0}),
        frame(1, gps_absent=False, gps={"latitude": 29.00001, "longitude": -95.0}),
    ]
    assets, provider, pipeline = Assets(frames), Provider(), PriorPipeline()
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    assert result.metrics.classifier_inputs == (1 if same_prior else 2)
    assert result.metrics.reused_classifier_inputs == int(same_prior)
    assert result.results[1].objects[0].reason == (
        "verified_track_reuse" if same_prior else "context_changed"
    )
    assert pipeline.snapshots == (
        [frozenset({42})] if same_prior else [frozenset({42}), frozenset({43})]
    )


def test_uncertain_raw_fallback_tracks_subject_without_reusing_predictions():
    frames = [frame(i) for i in range(4)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline([None] * 6)
    for item in frames:
        assets.data[(item.frame_id, "full")] = b"bird"
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    objects = [item.objects[0] for item in result.results]
    assert len({item.review_track_id for item in objects}) == 1
    assert objects[0].review_track_id is not None
    assert len({item.track_id for item in objects}) == 4
    assert all(item.review_required for item in objects)
    assert all(item.identification_provenance == "direct" for item in objects)
    assert result.metrics.reused_classifier_inputs == 0


def test_conflicting_preview_taxa_keep_review_only_subject_identity():
    frames = [frame(i) for i in range(3)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline([42, 43])
    result = advance(
        BurstWindow(frames, evidence=EvidencePolicy(max_reused_frames=1)),
        assets, provider, pipeline,
    )
    objects = [item.objects[0] for item in result.results]
    assert all(item.review_required for item in objects)
    assert objects[0].review_track_id is not None
    assert len({item.review_track_id for item in objects}) == 1


def test_raw_review_tracks_do_not_bridge_missing_subjects():
    frames = [frame(i) for i in range(4)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline([None] * 5)
    for item in frames:
        assets.data[(item.frame_id, "full")] = b"bird"
    assets.data[("f2", "full")] = b"empty"
    result = advance(BurstWindow(frames), assets, provider, pipeline)
    assert result.completed
    assert result.results[2].status == "no_detection"
    first = result.results[0].objects[0].review_track_id
    assert first is not None
    assert result.results[1].objects[0].review_track_id == first
    assert result.results[3].objects[0].review_track_id != first


def test_review_regions_continue_across_processing_windows():
    frames = [frame(i) for i in range(6)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    regions = ReviewRegions()
    first = advance(
        BurstWindow(frames[:3], review_regions=regions), assets, provider, pipeline,
    )
    second = advance(
        BurstWindow(frames[3:], review_regions=regions), assets, provider, pipeline,
    )
    objects = [row.objects[0] for row in first.results + second.results]
    assert objects[0].review_group_id is not None
    assert len({obj.review_group_id for obj in objects}) == 1
    assert len({obj.track_id for obj in objects}) == 2
    assert first.metrics.classifier_inputs == second.metrics.classifier_inputs == 1


def test_filters_low_confidence_and_blurred_full_quality_crops(monkeypatch):
    class MixedPipeline(Pipeline):
        def detect_pixels(self, image):
            return [BIRD, Detection(NEW.box, 0.4, 0),
                    Detection(BoundingBox(300, 300, 450, 450), 0.91, 0)]

    monkeypatch.setattr(
        "wild_catalog.burst.pipeline.crop_detail",
        lambda image, box: 0.08 if box == BIRD.box else 0.03,
    )
    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames), Provider(), MixedPipeline()
    assets.data[("f0", "full")] = b"bird"
    result = advance(
        BurstWindow(frames, min_detection_confidence=0.6, min_crop_detail=0.05),
        assets, provider, pipeline,
    )
    row = result.results[0]
    assert row.status == "identified"
    assert len(row.objects) == 1
    assert row.objects[0].detection_confidence == 0.95
    assert row.suppressed_detections == 2
    assert row.suppressed_low_confidence == row.suppressed_low_detail == 1
    assert result.metrics.classifier_inputs == 1


def test_preview_filter_requires_full_recheck_even_with_a_sharp_subject(monkeypatch):
    class MixedPipeline(Pipeline):
        def detect_pixels(self, image):
            return [BIRD, NEW]

    monkeypatch.setattr(
        "wild_catalog.burst.pipeline.crop_detail",
        lambda image, box: 0.02 if image.info["fixture"] == b"preview"
        and box == NEW.box else 0.1,
    )
    frames = [frame(0), frame(1)]
    assets, provider, pipeline = Assets(frames, b"preview"), Provider(), MixedPipeline()
    for item in frames:
        assets.data[(item.frame_id, "full")] = b"new"
    result = advance(
        BurstWindow(frames, min_crop_detail=0.05), assets, provider, pipeline,
    )
    assert result.completed
    assert all(len(row.objects) == 2 for row in result.results)
    assert all(row.suppressed_detections == 0 for row in result.results)
    assert all(row.fallback_reason == "preview_detection_filter" for row in result.results)
    assert result.metrics.full_decode_attempts == 2


def test_all_filtered_detections_leave_no_detection_not_a_negative_identification(monkeypatch):
    monkeypatch.setattr("wild_catalog.burst.pipeline.crop_detail", lambda image, box: 0.01)
    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f0", "full")] = b"bird"
    result = advance(
        BurstWindow(frames, min_crop_detail=0.05), assets, provider, pipeline,
    )
    assert result.results[0].status == "no_detection"
    assert result.results[0].objects == ()
    assert result.results[0].suppressed_low_detail == 1
    assert result.metrics.classifier_inputs == 0


def test_archive_scores_detections_even_when_filters_disabled(monkeypatch):
    monkeypatch.setattr("wild_catalog.burst.pipeline.crop_detail", lambda image, box: 0.01)
    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f0", "full")] = b"bird"
    evidence = []
    result = advance(
        BurstWindow(frames, evidence_sink=lambda entry, image: evidence.append(entry)),
        assets, provider, pipeline,
    )
    assert result.results[0].suppressed_detections == 0
    candidate = evidence[0]["detections"][0]
    assert candidate["crop_detail"] == 0.01
    assert candidate["confidence_failed"] is False
    assert candidate["detail_failed"] is False
    assert evidence[1]["kind"] == "classification"


def test_unscored_crop_is_retained(monkeypatch):
    monkeypatch.setattr("wild_catalog.burst.pipeline.crop_detail", lambda image, box: None)
    frames = [frame(0)]
    assets, provider, pipeline = Assets(frames), Provider(), Pipeline()
    assets.data[("f0", "full")] = b"bird"
    result = advance(
        BurstWindow(frames, min_crop_detail=0.05), assets, provider, pipeline,
    )
    assert result.results[0].status == "identified"
    assert result.results[0].suppressed_detections == 0
