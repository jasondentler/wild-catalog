from dataclasses import replace
from unittest.mock import Mock

import pytest

from wild_catalog.burst.evidence import EvidenceContext, EvidencePolicy, confident_taxon
from wild_catalog.burst.selective_classification import SelectiveClassifier
from wild_catalog.burst.tracking import TrackAssignment, TrackedFrame
from wild_catalog.burst.verification import SubjectObservation
from wild_catalog.core.types import BoundingBox, Detection, GpsCoordinates
from wild_catalog.identify_pipeline.prediction import CanonicalTaxon, Prediction

CONTEXT = EvidenceContext(GpsCoordinates(12, 34))
TAXON = CanonicalTaxon("inaturalist", 42)
OTHER = CanonicalTaxon("inaturalist", 43)


def predictions(taxon=TAXON, confidence=0.94):
    return (
        Prediction(confidence=confidence, canonical_taxon=taxon),
        Prediction(confidence=1 - confidence, canonical_taxon=OTHER if taxon == TAXON else TAXON),
    )


def subject(track="track-1", previous=None, *, appearance=0.2, x=0, reusable=True):
    observation = SubjectObservation(
        Detection(BoundingBox(x, 0, x + 100, 100), 0.95, 0),
        (x / 1000, 0, (x + 100) / 1000, 0.1),
        (appearance,) * 768,
        reusable,
    )
    return TrackAssignment(
        track, observation, previous, previous is not None,
        "verified_match" if previous is not None else "new_subject",
    )


def frame(fid, *subjects, full=False, independent=False):
    return TrackedFrame(fid, tuple(subjects), full, independent)


def test_redundant_frames_skip_inputs_without_inflating_confidence():
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    first = classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    second = classifier.classify_frame(
        frame("b", subject(previous="a", x=5)), CONTEXT, infer,
    )
    third = classifier.classify_frame(
        frame("c", subject(previous="b", x=7)), CONTEXT, infer,
    )
    assert infer.call_count == 1
    assert first.classifier_inputs == 1
    assert second.classifier_inputs == third.classifier_inputs == 0
    assert second.reused_inputs == third.reused_inputs == 1
    assert third.subjects[0].predictions == first.subjects[0].predictions
    assert third.subjects[0].evidence_frame_ids == ("a",)
    assert third.subjects[0].provenance == "propagated"
    assert third.subjects[0].detection.box == BoundingBox(7, 0, 107, 100)


def test_new_subject_is_classified_while_verified_subject_reuses():
    classifier = SelectiveClassifier()
    infer = Mock(side_effect=[predictions(), predictions(OTHER)])
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    result = classifier.classify_frame(
        frame("b", subject(previous="a"), subject("track-2", x=300)), CONTEXT, infer,
    )
    assert infer.call_count == 2
    assert result.classifier_inputs == result.reused_inputs == 1
    assert [item.provenance for item in result.subjects] == ["propagated", "direct"]
    assert result.subjects[1].predictions[0].canonical_taxon == OTHER


@pytest.mark.parametrize("context", [
    replace(CONTEXT, gps=GpsCoordinates(13, 34)),
    replace(CONTEXT, language="es-MX"),
    replace(CONTEXT, develop_id="edit-2"),
    replace(CONTEXT, pixel_profile="preview"),
])
def test_context_change_requires_direct_analysis(context):
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    result = classifier.classify_frame(frame("b", subject(previous="a")), context, infer)
    assert infer.call_count == 2
    assert result.subjects[0].reason == "context_changed"
    assert result.subjects[0].evidence_frame_ids == ("b",)


def test_anchor_drift_requires_fresh_complementary_evidence():
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    middle = classifier.classify_frame(
        frame("b", subject(previous="a", appearance=0.23)), CONTEXT, infer,
    )
    later = classifier.classify_frame(
        frame("c", subject(previous="b", appearance=0.26)), CONTEXT, infer,
    )
    assert middle.reused_inputs == 1
    assert later.classifier_inputs == 1
    assert later.subjects[0].reason == "complementary_view"
    assert later.subjects[0].evidence_frame_ids == ("c",)
    assert later.subjects[0].predictions[0].confidence == 0.94


def test_conflicting_direct_evidence_is_sticky_and_requires_review():
    classifier = SelectiveClassifier()
    infer = Mock(side_effect=[predictions(), predictions(OTHER), predictions(OTHER)])
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    conflict = classifier.classify_frame(
        frame("b", subject(previous="a")), CONTEXT, infer, keyframe=True,
    )
    followup = classifier.classify_frame(frame("c", subject(previous="b")), CONTEXT, infer)
    assert infer.call_count == 3
    assert conflict.subjects[0].review_required
    assert followup.subjects[0].review_required
    assert followup.subjects[0].reason == "conflicting_evidence"
    assert conflict.subjects[0].conflict_evidence_frame_ids == ("a", "b")
    assert followup.subjects[0].conflict_evidence_frame_ids == ("a", "b", "c")
    assert followup.subjects[0].provenance == "direct"


def test_uncertain_intermediate_does_not_erase_earlier_conflicting_taxon():
    classifier = SelectiveClassifier()
    infer = Mock(side_effect=[predictions(), predictions(None, 0.6), predictions(OTHER)])
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    uncertain = classifier.classify_frame(
        frame("b", subject(previous="a")), CONTEXT, infer, keyframe=True,
    )
    conflict = classifier.classify_frame(frame("c", subject(previous="b")), CONTEXT, infer)
    assert uncertain.subjects[0].review_required
    assert conflict.subjects[0].reason == "conflicting_evidence"
    assert conflict.subjects[0].review_required


@pytest.mark.parametrize("initial", [
    predictions(None),
    predictions(confidence=0.6),
    (Prediction(confidence=0.99, canonical_taxon=TAXON),),
    (
        Prediction(confidence=0.92, canonical_taxon=TAXON),
        Prediction(confidence=0.9, canonical_taxon=OTHER),
    ),
    (),
])
def test_uncertain_or_truncated_predictions_never_authorize_reuse(initial):
    classifier = SelectiveClassifier()
    infer = Mock(side_effect=[initial, predictions()])
    first = classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    later = classifier.classify_frame(frame("b", subject(previous="a")), CONTEXT, infer)
    assert first.subjects[0].review_required
    assert later.classifier_inputs == 1
    assert later.subjects[0].reason == "uncertain_evidence"


def test_synonym_does_not_count_as_competing_taxon():
    candidates = (
        Prediction(confidence=0.94, canonical_taxon=TAXON),
        Prediction(confidence=0.9, canonical_taxon=TAXON),
        Prediction(confidence=0.01, canonical_taxon=OTHER),
    )
    assert confident_taxon(candidates, EvidencePolicy()) == TAXON


def test_periodic_refresh_keyframe_and_forced_independent():
    classifier = SelectiveClassifier(EvidencePolicy(max_reused_frames=1))
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    classifier.classify_frame(frame("b", subject(previous="a")), CONTEXT, infer)
    refresh = classifier.classify_frame(frame("c", subject(previous="b")), CONTEXT, infer)
    key = classifier.classify_frame(
        frame("d", subject(previous="c")), CONTEXT, infer, keyframe=True,
    )
    forced = classifier.classify_frame(
        frame("e", subject(previous="d")), CONTEXT, infer, force_independent=True,
    )
    assert infer.call_count == 4
    assert refresh.subjects[0].reason == "periodic_refresh"
    assert key.subjects[0].reason == "selected_keyframe"
    assert forced.subjects[0].reason == "independent_required"


def test_missing_track_evidence_empty_frame_and_sequence_break():
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    assert classifier.classify_frame(frame("b"), CONTEXT, infer).subjects == ()
    reentry = classifier.classify_frame(frame("c", subject(previous="a")), CONTEXT, infer)
    assert reentry.subjects[0].reason == "missing_track_evidence"
    classifier.break_sequence()
    assert classifier.classify_frame(
        frame("d", subject(previous="c")), CONTEXT, infer,
    ).classifier_inputs == 1


def test_full_quality_escalation_emits_no_predictions_and_clears_state():
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    with pytest.raises(ValueError, match="full-quality"):
        classifier.classify_frame(frame("b", subject(previous="a"), full=True), CONTEXT, infer)
    assert infer.call_count == 1
    result = classifier.classify_frame(frame("c", subject(previous="a")), CONTEXT, infer)
    assert result.classifier_inputs == 1


def test_independent_frame_does_not_seed_reuse():
    classifier = SelectiveClassifier()
    infer = Mock(return_value=predictions())
    classifier.classify_frame(frame("a", subject(), independent=True), CONTEXT, infer)
    result = classifier.classify_frame(frame("b", subject(previous="a")), CONTEXT, infer)
    assert result.classifier_inputs == 1
    assert result.subjects[0].reason == "missing_track_evidence"


def test_invalid_evidence_policy():
    with pytest.raises(ValueError):
        EvidencePolicy(max_reused_frames=-1)


def test_classification_failure_invalidates_prior_evidence():
    classifier = SelectiveClassifier()
    infer = Mock(side_effect=[predictions(), RuntimeError("failure"), predictions()])
    classifier.classify_frame(frame("a", subject()), CONTEXT, infer)
    with pytest.raises(RuntimeError, match="failure"):
        classifier.classify_frame(
            frame("b", subject(previous="a")), CONTEXT, infer, keyframe=True,
        )
    result = classifier.classify_frame(frame("c", subject(previous="a")), CONTEXT, infer)
    assert result.classifier_inputs == 1
    assert result.subjects[0].reason == "missing_track_evidence"
