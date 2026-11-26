from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image, ImageDraw, ImageFilter

from wild_catalog.burst.grouping import GroupingPolicy, group_frames
from wild_catalog.burst.keyframes import KeyframePolicy, select_keyframes
from wild_catalog.burst.previews import describe_preview, preview_distance
from wild_catalog.identify_pipeline.batch_models import FrameSpec

START = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def frame(index, **overrides):
    values = {
        "frame_id": f"f{index}",
        "source_id": f"s{index}",
        "camera_id": "camera1",
        "session_id": "session1",
        "captured_at": START + timedelta(milliseconds=100 * index),
        "fractional_digits": 3,
        "representations": [
            {"representation_id": "raw", "role": "full", "filename": f"{index}.ARW"},
        ],
    }
    values.update(overrides)
    return FrameSpec.model_validate(values)


def features(color="black", size=(128, 128)):
    with Image.new("RGB", size, color) as image:
        result = describe_preview(image)
    assert result is not None
    return result


def previews(frames):
    return {item.frame_id: features() for item in frames}


def test_redundant_burst_preserves_manifest_order():
    frames = [frame(i) for i in range(5)]
    groups = group_frames(frames, previews(frames))
    assert len(groups) == 1
    assert groups[0].frame_ids == tuple(item.frame_id for item in frames)


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"camera_id": "camera2"}, "camera_or_session_change"),
    ({"session_id": "session2"}, "camera_or_session_change"),
    ({"burst_id": "new"}, "burst_hint_change"),
    ({"fractional_digits": 0}, "imprecise_timestamp"),
    ({"captured_at": None, "fractional_digits": None}, "missing_or_incompatible_timestamp"),
    ({"captured_at": START}, "ambiguous_order"),
    ({"captured_at": START - timedelta(seconds=1)}, "ambiguous_order"),
    ({"captured_at": START + timedelta(seconds=2)}, "capture_gap"),
    ({"captured_at": START.replace(tzinfo=None)}, "missing_or_incompatible_timestamp"),
    ({"source_id": "s0"}, "repeated_source"),
])
def test_ambiguous_or_incompatible_capture_splits(overrides, reason):
    frames = [frame(0), frame(1, **overrides)]
    groups = group_frames(frames, previews(frames))
    assert [group.frame_ids for group in groups] == [("f0",), ("f1",)]
    assert groups[1].start_reason == reason


def test_timestamp_proximity_without_sequence_context_is_insufficient():
    frames = [
        frame(0, camera_id=None, session_id=None),
        frame(1, camera_id=None, session_id=None),
    ]
    groups = group_frames(frames, previews(frames))
    assert groups[1].start_reason == "missing_sequence_context"


def test_explicit_burst_can_use_ordered_whole_second_timestamps():
    frames = [
        frame(i, burst_id="burst", captured_at=START, fractional_digits=0)
        for i in range(3)
    ]
    assert group_frames(frames, previews(frames))[0].frame_ids == ("f0", "f1", "f2")


def test_explicit_burst_still_splits_scene_changes_and_missing_previews():
    frames = [frame(i, burst_id="burst") for i in range(4)]
    images = {"f0": features(), "f1": features("white"), "f3": features("white")}
    groups = group_frames(frames, images)
    assert [item.frame_ids for item in groups] == [("f0",), ("f1",), ("f2",), ("f3",)]
    assert groups[1].start_reason == "scene_change"
    assert groups[2].start_reason == "missing_preview"


def test_anchor_comparison_prevents_chaining_and_respects_group_cap():
    frames = [frame(i) for i in range(4)]
    images = {
        f"f{i}": features((i * 25, i * 25, i * 25))
        for i in range(4)
    }
    groups = group_frames(frames, images)
    assert groups[0].frame_ids == ("f0", "f1")
    assert groups[1].start_reason == "scene_change"
    capped = group_frames(frames, previews(frames), GroupingPolicy(max_group_frames=2))
    assert [group.frame_ids for group in capped] == [("f0", "f1"), ("f2", "f3")]


def test_non_adjacent_repeated_source_splits_group():
    frames = [frame(0), frame(1), frame(2, source_id="s0")]
    groups = group_frames(frames, previews(frames))
    assert groups[1].start_reason == "repeated_source"


def test_preview_descriptor_rejects_tiny_images_and_distinguishes_aspect():
    with Image.new("RGB", (32, 32)) as image:
        assert describe_preview(image) is None
    assert preview_distance(features(), features()) == 0
    assert preview_distance(features(), features(size=(128, 256))) == 1


def test_keyframe_selection_prefers_sharper_later_frame():
    with Image.new("RGB", (256, 256), "black") as image:
        draw = ImageDraw.Draw(image)
        for offset in range(0, 256, 32):
            draw.rectangle((offset, 0, offset + 15, 255), fill="white")
        with image.filter(ImageFilter.GaussianBlur(8)) as blurred:
            images = {"f0": describe_preview(blurred), "f1": describe_preview(image)}
    keys = select_keyframes(("f0", "f1"), images, KeyframePolicy(max_initial_frames=1))
    assert keys[0].frame_id == "f1"
    assert keys[0].reason == "sharpest_preview"


def test_keyframes_are_deterministic_and_missing_previews_force_fallback():
    images = {"f0": features(), "f1": features(), "f2": features("white")}
    keys = select_keyframes(("f0", "f1", "f2", "f3"), images)
    assert [(item.frame_id, item.reason) for item in keys] == [
        ("f0", "sharpest_preview"),
        ("f2", "complementary_preview"),
        ("f3", "preview_unavailable"),
    ]
    assert select_keyframes(("f0", "f1"), {})[1].reason == "preview_unavailable"


def test_empty_duplicate_and_invalid_policies():
    assert group_frames([], {}) == ()
    assert select_keyframes([], {}) == ()
    with pytest.raises(ValueError, match="Duplicate"):
        group_frames([frame(0), frame(0)], {})
    with pytest.raises(ValueError, match="Duplicate"):
        select_keyframes(("f0", "f0"), {})
    with pytest.raises(ValueError):
        GroupingPolicy(max_gap_seconds=0)
    with pytest.raises(ValueError):
        KeyframePolicy(max_initial_frames=0)


def test_optional_camera_id_still_requires_session_and_visual_continuity():
    frames = [frame(i, camera_id=None) for i in range(3)]
    assert group_frames(frames, previews(frames))[0].frame_ids == ("f0", "f1", "f2")
    images = previews(frames)
    images["f2"] = features("white")
    assert group_frames(frames, images)[1].start_reason == "scene_change"
    frames[2] = frame(2, camera_id="known")
    assert group_frames(frames, previews(frames))[1].start_reason == "camera_or_session_change"
