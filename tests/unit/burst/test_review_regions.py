"""Regression geometry from the DSC07811/12/13 and DSC07861/62 diagnostics."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from wild_catalog.burst.previews import PreviewFeatures
from wild_catalog.burst.review_regions import ReviewRegions
from wild_catalog.burst.verification import NormalizedBox, SubjectObservation
from wild_catalog.core.types import BoundingBox, Detection
from wild_catalog.identify_pipeline.batch_models import FrameSpec

START = datetime(2026, 11, 24, tzinfo=UTC)
SCENE = PreviewFeatures(1.5, (0.2,) * 192, 0.01)
SPACE = "full:full_quality"


def frame(index: int, **overrides) -> FrameSpec:
    return FrameSpec.model_validate({
        "frame_id": f"f{index}", "source_id": f"s{index}",
        "session_id": "shoot", "captured_at": START + timedelta(milliseconds=100 * index),
        "fractional_digits": 3, "gps_absent": True,
        "representations": [
            {"representation_id": "full", "role": "full", "filename": "source.ARW"},
        ],
        **overrides,
    })


def observation(
    box: NormalizedBox, confidence: float, class_id: int = 0,
) -> SubjectObservation:
    return SubjectObservation(
        Detection(BoundingBox(*(round(value * 10000) for value in box)), confidence, class_id),
        box, (0.3,) * 768, confidence >= 0.6,
    )


def test_weak_nested_water_boxes_are_review_candidates_not_suppressed():
    regions = ReviewRegions()
    left = observation((0.1127, 0.2079, 0.2434, 0.3062), 0.4781)
    wide = observation((0.3774, 0.2178, 0.5697, 0.3018), 0.5363)
    narrow = observation((0.3785, 0.2195, 0.4637, 0.2776), 0.3118)
    narrower = observation((0.3614, 0.2225, 0.4696, 0.2846), 0.4132)
    wider = observation((0.3602, 0.2213, 0.5768, 0.3045), 0.4075)
    other = observation((0.0425, 0.0473, 0.3431, 0.1977), 0.353)
    first, = regions.advance(frame(0), SCENE, SPACE, (left,))
    second = regions.advance(frame(1), SCENE, SPACE, (wide, narrow))
    third = regions.advance(frame(2), SCENE, SPACE, (narrower, wider, other))
    assert first != second[0]
    assert second[0] == second[1] == third[0] == third[1]
    assert third[2] not in (first, second[0])
    assert not wide.reusable and not narrow.reusable


def test_duplicate_snail_boxes_do_not_split_manual_region():
    regions = ReviewRegions()
    a = observation((0.2277, 0.2031, 0.6992, 0.7264), 0.9319)
    b = observation((0.225, 0.204, 0.6967, 0.7252), 0.928)
    duplicate = observation(b.normalized_box, 0.3034, 1)
    first, = regions.advance(frame(0), SCENE, SPACE, (a,))
    assert regions.advance(frame(1), SCENE, SPACE, (b, duplicate)) == (first, first)


def test_review_regions_respect_scene_time_and_representation_boundaries():
    regions = ReviewRegions()
    obj = observation((0.2, 0.2, 0.5, 0.5), 0.9)
    first, = regions.advance(frame(0), SCENE, SPACE, (obj,))
    second, = regions.advance(frame(1), SCENE, "preview:supplied_preview", (obj,))
    third, = regions.advance(frame(2, session_id="other"), SCENE, SPACE, (obj,))
    fourth, = regions.advance(frame(60, session_id="other"), SCENE, SPACE, (obj,))
    changed = PreviewFeatures(1.5, (0.8,) * 192, 0.01)
    fifth, = regions.advance(frame(61, session_id="other"), changed, SPACE, (obj,))
    assert len({first, second, third, fourth, fifth}) == 5


def test_review_regions_allow_compatible_preview_raw_transition():
    regions = ReviewRegions()
    subject = observation((0.2, 0.2, 0.5, 0.5), 0.9)
    first, = regions.advance(
        frame(0), SCENE, SPACE, (subject,), dimensions=(1200, 800),
    )
    second, = regions.advance(
        frame(1), SCENE, "preview:supplied_preview", (subject,), dimensions=(600, 400),
    )
    assert first == second
    assert regions.last_boundary is None
    third, = regions.advance(
        frame(2), SCENE, SPACE, (subject,), dimensions=(800, 800),
    )
    assert third != second
    assert regions.last_boundary == "representation_change"


def test_review_region_follows_motion_across_inference_windows():
    regions = ReviewRegions()
    ids = []
    for index in range(38):
        x = 0.15 + index * 0.005
        subject = observation((x, 0.2, x + 0.3, 0.7), 0.9)
        ids.extend(regions.advance(
            frame(index), SCENE, SPACE, (subject,),
            track_ids=(f"window-{index // 16}:track-1",),
        ))
    assert len(set(ids)) == 1


def test_review_region_follows_snail_during_camera_pan():
    regions = ReviewRegions()
    ids = []
    for index in range(16):
        x = 0.227 + index * 0.012
        y = 0.20 + index * 0.008
        subject = observation((x, y, x + 0.47, y + 0.52), 0.93)
        level = 0.2 + index * 0.01 + (0.13 if index == 15 else 0)
        scene = PreviewFeatures(1.5, (level,) * 192, 0.01)
        ids.extend(regions.advance(
            frame(index), scene, SPACE, (subject,),
            track_ids=(f"independent-{index}",),
        ))
    assert len(set(ids)) == 1


def test_review_region_does_not_bridge_large_scene_jump():
    regions = ReviewRegions()
    subject = observation((0.2, 0.2, 0.5, 0.5), 0.9)
    first, = regions.advance(frame(0), SCENE, SPACE, (subject,))
    changed = PreviewFeatures(1.5, (0.7,) * 192, 0.01)
    second, = regions.advance(frame(1), changed, SPACE, (subject,))
    assert first != second
    assert regions.last_boundary == "scene_change"


def test_review_region_reports_unmatched_subject():
    regions = ReviewRegions()
    first, = regions.advance(
        frame(0), SCENE, SPACE, (observation((0.1, 0.1, 0.3, 0.3), 0.9),),
    )
    second, = regions.advance(
        frame(1), SCENE, SPACE, (observation((0.6, 0.6, 0.8, 0.8), 0.9),),
    )
    assert first != second
    assert regions.last_boundary == "region_no_match"


def test_clipped_subjects_group_across_short_gaps_for_manual_review():
    regions = ReviewRegions()
    subject = replace(
        observation((0.2, 0.1, 1.0, 0.7), 0.9), geometry_clipped=True, reusable=False,
    )
    moved = replace(
        observation((0.22, 0.1, 1.0, 0.7), 0.9), geometry_clipped=True, reusable=False,
    )
    first, = regions.advance(frame(0), SCENE, SPACE, (subject,))
    second, = regions.advance(frame(1), SCENE, SPACE, (moved,))
    assert first == second
    assert not moved.reusable
    regions.advance(frame(2), SCENE, SPACE, ())
    third, = regions.advance(frame(3), SCENE, SPACE, (subject,))
    assert third == second
    normal = replace(subject, geometry_clipped=False, reusable=True)
    fourth, = regions.advance(frame(4), SCENE, SPACE, (normal,))
    assert fourth != third
    # Three missing frames exceed the two-frame gap allowance.
    regions.advance(frame(5), SCENE, SPACE, ())
    regions.advance(frame(6), SCENE, SPACE, ())
    fifth, = regions.advance(frame(7), SCENE, SPACE, (subject,))
    assert fifth != third


def test_clipped_subjects_do_not_merge_ambiguous_or_incompatible_views():
    regions = ReviewRegions()
    subject = replace(
        observation((0.2, 0.1, 1.0, 0.7), 0.9), geometry_clipped=True, reusable=False,
    )
    first, = regions.advance(
        frame(0), SCENE, SPACE, (subject,), dimensions=(1200, 800),
    )
    pair = regions.advance(
        frame(1), SCENE, SPACE, (subject, subject), dimensions=(1200, 800),
    )
    assert len(set((first, *pair))) == 3
    next_id, = regions.advance(
        frame(2), SCENE, SPACE, (subject,), dimensions=(1200, 800),
    )
    assert next_id not in pair
    changed, = regions.advance(
        frame(3), SCENE, "preview:supplied_preview", (subject,), dimensions=(600, 400),
    )
    assert changed != next_id


def test_edge_review_matches_weak_exact_boundary_box_without_merging_bird():
    regions = ReviewRegions()
    reed = replace(
        observation((0.372, 0, 0.547, 0.591), 0.35), geometry_clipped=True,
    )
    bird = observation((0.411, 0.343, 0.546, 0.585), 0.85)
    bird_id, reed_id = regions.advance(frame(0), SCENE, SPACE, (bird, reed))
    regions.advance(frame(1), SCENE, SPACE, (bird,))
    regions.advance(frame(2), SCENE, SPACE, (bird,))
    exact_edge = observation((0.396, 0, 0.567, 0.613), 0.41)
    ids = regions.advance(frame(3), SCENE, SPACE, (bird, exact_edge))
    assert ids == (bird_id, reed_id)
    assert reed_id.startswith("edge-region-")
    assert regions.advance(frame(4), SCENE, SPACE, (bird, reed)) == ids


def test_edge_review_cannot_bridge_intervening_representation_change():
    regions = ReviewRegions()
    reed = replace(
        observation((0.372, 0, 0.547, 0.591), 0.35), geometry_clipped=True,
    )
    first, = regions.advance(
        frame(0), SCENE, SPACE, (reed,), dimensions=(1200, 800),
    )
    regions.advance(
        frame(1), SCENE, "preview:supplied_preview", (), dimensions=(600, 400),
    )
    second, = regions.advance(
        frame(2), SCENE, SPACE, (reed,), dimensions=(1200, 800),
    )
    assert first != second
