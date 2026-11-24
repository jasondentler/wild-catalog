import pytest
from PIL import Image, ImageDraw

from wild_catalog.burst.tracking import SubjectTracker, TrackingPolicy, box_iou
from wild_catalog.burst.verification import VerificationPolicy, verify_frame
from wild_catalog.core.types import BoundingBox, Detection

POLICY = VerificationPolicy(min_preview_side=100, min_crop_side=12)


def detection(x, y, width=40, height=40, confidence=0.95, class_id=0):
    return Detection(BoundingBox(x, y, x + width, y + height), confidence, class_id)


def observe(frame_id, detections, *, colors=None, is_preview=False, size=(200, 200)):
    # Draw each synthetic subject in the exact detection box; current geometry
    # and appearance are independent of its previous-frame identity.
    with Image.new("RGB", size, "gray") as image:
        draw = ImageDraw.Draw(image)
        if colors is None:
            colors = ["white"] * len(detections)
        for item, color in zip(detections, colors, strict=True):
            box = item.box
            if box.width > 0 and box.height > 0:
                draw.rectangle(
                    (box.xmin, box.ymin, box.xmax - 1, box.ymax - 1),
                    fill="black",
                )
                draw.rectangle(
                    (box.xmin, box.ymin, box.xmin + box.width // 2, box.ymax - 1),
                    fill=color,
                )
        return verify_frame(
            frame_id, image, detections, is_preview=is_preview, policy=POLICY,
        )


def test_moving_subject_retains_track_and_current_geometry():
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(20, 20)]))
    second = tracker.advance(observe("b", [detection(25, 22)]))
    assert not first.assignments[0].association_verified
    match = second.assignments[0]
    assert match.association_verified
    assert match.previous_frame_id == "a"
    assert match.track_id == first.assignments[0].track_id
    assert match.observation.detection.box == BoundingBox(25, 22, 65, 62)


def test_new_subject_cannot_inherit_existing_track():
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(10, 10)]))
    second = tracker.advance(observe("b", [detection(12, 12), detection(140, 140)]))
    match, newcomer = second.assignments
    assert match.track_id == first.assignments[0].track_id
    assert match.association_verified
    assert newcomer.track_id != match.track_id
    assert newcomer.previous_frame_id is None
    assert not newcomer.association_verified
    assert newcomer.reason == "new_subject"


def test_empty_frame_retires_track_and_reentry_is_new():
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(20, 20)]))
    empty = tracker.advance(observe("b", []))
    assert empty.assignments == ()
    assert not empty.requires_independent
    reentry = tracker.advance(observe("c", [detection(20, 20)]))
    assert reentry.assignments[0].track_id != first.assignments[0].track_id
    assert not reentry.assignments[0].association_verified


def test_crossing_subjects_are_not_greedily_associated():
    tracker = SubjectTracker()
    tracker.advance(observe("a", [detection(25, 25), detection(70, 25)]))
    result = tracker.advance(observe("b", [detection(45, 25), detection(50, 25)]))
    assert all(not item.association_verified for item in result.assignments)
    assert all(item.reason == "ambiguous_association" for item in result.assignments)
    assert len({item.track_id for item in result.assignments}) == 2


def test_one_prior_subject_and_two_nearby_candidates_is_ambiguous():
    tracker = SubjectTracker()
    tracker.advance(observe("a", [detection(30, 30)]))
    result = tracker.advance(observe("b", [detection(30, 30), detection(55, 30)]))
    assert all(item.reason == "ambiguous_association" for item in result.assignments)
    assert all(not item.association_verified for item in result.assignments)


@pytest.mark.parametrize(("second", "colors"), [
    (detection(20, 20), ["blue"]),
    (detection(36, 20), ["white"]),
    (detection(20, 20, class_id=1), ["white"]),
])
def test_appearance_motion_or_detector_class_change_requires_new_analysis(second, colors):
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(20, 20)]))
    # A 16-pixel displacement remains inside the broad ambiguity gate but
    # exceeds the strict IoU gate for these 40-pixel boxes.
    result = tracker.advance(observe("b", [second], colors=colors))
    assert not result.assignments[0].association_verified
    assert result.assignments[0].track_id != first.assignments[0].track_id
    assert result.assignments[0].reason == "appearance_or_motion_change"


def test_weak_preview_requests_full_quality_and_breaks_track():
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(20, 20)]))
    weak = observe("b", [detection(20, 20, confidence=0.4)], is_preview=True)
    assert weak.reasons == ("low_detection_confidence",)
    result = tracker.advance(weak)
    assert result.requires_full_quality
    assert result.requires_independent
    assert not result.assignments[0].association_verified
    next_frame = tracker.advance(observe("c", [detection(20, 20)]))
    assert next_frame.assignments[0].track_id != first.assignments[0].track_id
    assert not next_frame.assignments[0].association_verified


def test_empty_preview_is_not_definitive_absence():
    verified = observe("a", [], is_preview=True)
    assert verified.requires_full_quality
    assert verified.requires_independent
    assert "empty_preview" in verified.reasons
    assert verified.subjects == ()


def test_small_preview_and_small_subject_escalate():
    verified = observe("a", [detection(1, 1, 8, 8)], is_preview=True, size=(80, 80))
    assert verified.requires_full_quality
    assert "small_preview" in verified.reasons
    assert "small_subject" in verified.reasons


def test_flat_subject_appearance_does_not_authorize_reuse():
    with Image.new("RGB", (200, 200), "gray") as image:
        verified = verify_frame(
            "a", image, [detection(20, 20)], is_preview=False, policy=POLICY,
        )
    assert verified.requires_independent
    assert not verified.requires_full_quality
    assert not verified.subjects[0].reusable
    assert "weak_appearance" in verified.reasons


def test_invalid_geometry_is_not_reported_as_verified_presence():
    verified = observe("a", [detection(-5, 0)], is_preview=True)
    assert verified.subjects == ()
    assert verified.requires_full_quality
    assert verified.reasons == ("invalid_geometry",)


def test_aspect_change_and_explicit_group_break_do_not_reuse_ids():
    tracker = SubjectTracker()
    first = tracker.advance(observe("a", [detection(20, 20)]))
    second = tracker.advance(observe("b", [detection(20, 20)], size=(200, 300)))
    assert not second.assignments[0].association_verified
    tracker.break_sequence()
    third = tracker.advance(observe("c", [detection(20, 20)], size=(200, 300)))
    assert len({
        first.assignments[0].track_id,
        second.assignments[0].track_id,
        third.assignments[0].track_id,
    }) == 3


def test_duplicate_frame_and_invalid_policy_rejected():
    tracker = SubjectTracker()
    frame = observe("a", [])
    tracker.advance(frame)
    with pytest.raises(ValueError, match="already processed"):
        tracker.advance(frame)
    with pytest.raises(ValueError):
        TrackingPolicy(min_iou=0)
    with pytest.raises(ValueError):
        VerificationPolicy(min_crop_side=0)


def test_normalized_iou():
    assert box_iou((0, 0, 1, 1), (0, 0, 1, 1)) == 1
    assert box_iou((0, 0, 0.5, 0.5), (0.5, 0.5, 1, 1)) == 0


def test_full_quality_clips_overflow_and_prevents_reuse():
    verified = observe("a", [detection(-1, 3, width=200, height=199)])
    assert len(verified.subjects) == 1
    subject = verified.subjects[0]
    assert subject.detection.box == BoundingBox(0, 3, 199, 200)
    assert subject.geometry_clipped
    assert not subject.reusable
    assert "clipped_geometry" in verified.reasons
    assert not verified.requires_full_quality


def test_full_quality_preserves_valid_subject_when_another_box_has_no_intersection():
    verified = observe("a", [detection(20, 20), detection(250, 250)])
    assert len(verified.subjects) == 1
    assert verified.subjects[0].detection.box == BoundingBox(20, 20, 60, 60)
    assert "invalid_geometry" in verified.reasons

@pytest.mark.parametrize("overflow", [1, 2])
def test_minor_preview_overflow_is_clipped_without_escalation(overflow):
    verified = observe("a", [detection(-overflow, 3, width=200, height=199)],
                       is_preview=True)
    assert len(verified.subjects) == 1
    subject = verified.subjects[0]
    assert subject.detection.box == BoundingBox(0, 3, 200 - overflow, 200)
    assert subject.geometry_clipped
    assert subject.reusable
    assert not verified.requires_full_quality
    assert not verified.requires_independent


def test_minor_overflow_does_not_override_other_preview_safety_checks():
    verified = observe("a", [detection(-1, 3, confidence=0.4)], is_preview=True)
    assert verified.requires_full_quality
    assert not verified.subjects[0].reusable


def test_nonintersecting_preview_still_escalates():
    verified = observe("a", [detection(200, 3, width=1)], is_preview=True)
    assert verified.subjects == ()
    assert verified.requires_full_quality
