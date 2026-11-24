"""Apply selective classification to verified tracks, with auditable provenance."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from wild_catalog.burst.evidence import (
    DirectEvidence,
    EvidenceContext,
    EvidencePolicy,
    TrackEvidence,
    confident_taxon,
    incorporate,
    reuse_blocker,
)
from wild_catalog.burst.tracking import TrackedFrame
from wild_catalog.core.types import Detection
from wild_catalog.identify_pipeline.prediction import Prediction

ClassifySubject = Callable[[Detection], tuple[Prediction, ...]]


@dataclass(frozen=True, slots=True)
class SubjectIdentification:
    track_id: str
    detection: Detection
    predictions: tuple[Prediction, ...]
    provenance: Literal["direct", "propagated"]
    evidence_frame_ids: tuple[str, ...]
    reason: str
    review_required: bool
    conflict_evidence_frame_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    frame_id: str
    subjects: tuple[SubjectIdentification, ...]
    classifier_inputs: int
    reused_inputs: int


class SelectiveClassifier:
    """A per-sequence evidence store. No images or global caches are retained."""

    def __init__(self, policy: EvidencePolicy | None = None) -> None:
        self._policy = policy or EvidencePolicy()
        self._states: dict[str, TrackEvidence] = {}

    def break_sequence(self) -> None:
        self._states.clear()

    def classify_frame(
        self,
        frame: TrackedFrame,
        context: EvidenceContext,
        classify: ClassifySubject,
        *,
        force_independent: bool = False,
        keyframe: bool = False,
    ) -> ClassificationResult:
        if frame.requires_full_quality:
            # Do not emit preview predictions where verification explicitly
            # requested escalation. The orchestrator must resolve that first.
            self.break_sequence()
            raise ValueError("Frame requires full-quality analysis")

        previous = self._states
        # If classification raises, the old anchor cannot be reused by a
        # subsequent frame after a partially processed or failed frame.
        self._states = {}
        active: dict[str, TrackEvidence] = {}
        outputs: list[SubjectIdentification] = []
        direct_count = reused_count = 0
        for assignment in frame.assignments:
            track_id = assignment.track_id
            prior = previous.get(track_id)
            if (
                not assignment.association_verified
                or prior is None
                or prior.last_frame_id != assignment.previous_frame_id
                or frame.requires_independent
            ):
                prior = None
            reason = reuse_blocker(assignment, prior, context, self._policy)
            if force_independent or frame.requires_independent:
                reason = "independent_required"
            elif keyframe:
                reason = "selected_keyframe"

            if reason is None and prior is not None:
                evidence = prior.selected
                active[track_id] = replace(
                    prior, last_frame_id=frame.frame_id, reused_frames=prior.reused_frames + 1,
                )
                outputs.append(SubjectIdentification(
                    track_id, assignment.observation.detection, evidence.predictions,
                    "propagated", (evidence.frame_id,), "verified_track_reuse", False,
                ))
                reused_count += 1
                continue

            predictions = tuple(classify(assignment.observation.detection))
            direct_count += 1
            direct = DirectEvidence(frame.frame_id, assignment.observation, context, predictions)
            state = incorporate(prior, direct, self._policy)
            review = state.conflicting or confident_taxon(predictions, self._policy) is None
            if assignment.observation.reusable and not frame.requires_independent:
                active[track_id] = state
            outputs.append(SubjectIdentification(
                track_id, assignment.observation.detection, predictions,
                "direct", (frame.frame_id,),
                "conflicting_evidence" if state.conflicting else (reason or "direct_analysis"),
                review,
                state.direct_frame_ids if state.conflicting else (),
            ))

        # Retire missing tracks. A subject cannot inherit across a failed,
        # missing or empty frame; orchestration must break state on failure.
        self._states = active
        return ClassificationResult(frame.frame_id, tuple(outputs), direct_count, reused_count)
