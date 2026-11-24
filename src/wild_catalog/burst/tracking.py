"""Conservative consecutive-frame association.

Tracks describe observed subjects within one candidate burst only. A match is a
candidate for evidence reuse, not authorization to inherit a species prediction.
"""

from dataclasses import dataclass
from math import hypot, isfinite

import numpy as np

from wild_catalog.burst.verification import NormalizedBox, SubjectObservation, VerifiedFrame


@dataclass(frozen=True, slots=True)
class TrackingPolicy:
    min_iou: float = 0.45
    max_center_distance: float = 0.08
    max_appearance_distance: float = 0.09
    ambiguity_center_distance: float = 0.15
    max_aspect_change: float = 0.05

    def __post_init__(self) -> None:
        values = (
            self.min_iou, self.max_center_distance, self.max_appearance_distance,
            self.ambiguity_center_distance, self.max_aspect_change,
        )
        if (
            any(not isfinite(value) or not 0 <= value <= 1 for value in values)
            or self.min_iou <= 0
            or self.max_center_distance > self.ambiguity_center_distance
        ):
            raise ValueError("Invalid tracking policy")


@dataclass(frozen=True, slots=True)
class TrackAssignment:
    track_id: str
    observation: SubjectObservation
    previous_frame_id: str | None
    association_verified: bool
    reason: str


@dataclass(frozen=True, slots=True)
class TrackedFrame:
    frame_id: str
    assignments: tuple[TrackAssignment, ...]
    requires_full_quality: bool
    requires_independent: bool


@dataclass(frozen=True, slots=True)
class _Track:
    track_id: str
    frame_id: str
    observation: SubjectObservation


def box_iou(first: NormalizedBox, second: NormalizedBox) -> float:
    x0, y0 = max(first[0], second[0]), max(first[1], second[1])
    x1, y1 = min(first[2], second[2]), min(first[3], second[3])
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if intersection == 0:
        return 0.0
    area_a = (first[2] - first[0]) * (first[3] - first[1])
    area_b = (second[2] - second[0]) * (second[3] - second[1])
    return intersection / (area_a + area_b - intersection)


def center_distance(first: NormalizedBox, second: NormalizedBox) -> float:
    return hypot(
        (first[0] + first[2] - second[0] - second[2]) / 2,
        (first[1] + first[3] - second[1] - second[3]) / 2,
    )


def appearance_distance(first: SubjectObservation, second: SubjectObservation) -> float:
    return float(np.mean(np.abs(np.asarray(first.appearance) - np.asarray(second.appearance))))


class SubjectTracker:
    """Deterministic tracker with no bridge across gaps, ambiguity or weak evidence."""

    def __init__(self, policy: TrackingPolicy | None = None) -> None:
        self._policy = policy or TrackingPolicy()
        self._active: tuple[_Track, ...] = ()
        self._seen: set[str] = set()
        self._next_id = 1
        self._aspect: float | None = None

    def break_sequence(self) -> None:
        """Discard association state, but keep IDs unique within the tracker."""
        self._active = ()
        self._aspect = None

    def _new(self, observation: SubjectObservation, reason: str) -> TrackAssignment:
        track_id = f"track-{self._next_id}"
        self._next_id += 1
        return TrackAssignment(track_id, observation, None, False, reason)

    def _near(self, first: SubjectObservation, second: SubjectObservation) -> bool:
        # Broad ambiguity gate deliberately ignores appearance and class. An
        # overlapping incompatible candidate is still a reason not to reuse.
        return (
            box_iou(first.normalized_box, second.normalized_box) > 0
            or center_distance(first.normalized_box, second.normalized_box)
            <= self._policy.ambiguity_center_distance
        )

    def _compatible(self, first: SubjectObservation, second: SubjectObservation) -> bool:
        return (
            first.reusable
            and second.reusable
            and first.detection.class_id == second.detection.class_id
            and box_iou(first.normalized_box, second.normalized_box) >= self._policy.min_iou
            and center_distance(first.normalized_box, second.normalized_box)
            <= self._policy.max_center_distance
            and appearance_distance(first, second) <= self._policy.max_appearance_distance
        )

    def advance(self, frame: VerifiedFrame) -> TrackedFrame:
        if frame.frame_id in self._seen:
            raise ValueError("Frame already processed by tracker")
        self._seen.add(frame.frame_id)
        width, height = frame.dimensions
        aspect = width / height
        if self._aspect is not None and abs(aspect / self._aspect - 1) > (
            self._policy.max_aspect_change
        ):
            self.break_sequence()
        self._aspect = aspect

        if frame.requires_independent:
            self.break_sequence()
            return TrackedFrame(
                frame.frame_id,
                tuple(self._new(subject, "independent_required") for subject in frame.subjects),
                frame.requires_full_quality,
                True,
            )

        # Require a mutually unique candidate in the broad gate. Even when the
        # strict score prefers one animal, competing nearby animals invalidate
        # association rather than risking an identity switch.
        candidates = [
            [i for i, track in enumerate(self._active) if self._near(track.observation, subject)]
            for subject in frame.subjects
        ]
        counts = [0] * len(self._active)
        for indexes in candidates:
            for index in indexes:
                counts[index] += 1

        assignments: list[TrackAssignment] = []
        for subject, indexes in zip(frame.subjects, candidates, strict=True):
            if not indexes:
                assignments.append(self._new(subject, "new_subject"))
                continue
            if len(indexes) != 1 or counts[indexes[0]] != 1:
                assignments.append(self._new(subject, "ambiguous_association"))
                continue
            track = self._active[indexes[0]]
            if not self._compatible(track.observation, subject):
                assignments.append(self._new(subject, "appearance_or_motion_change"))
                continue
            assignments.append(TrackAssignment(
                track.track_id, subject, track.frame_id, True, "verified_match",
            ))

        # Only this frame's detector observations remain active. Unseen tracks
        # are retired immediately; re-entry starts a new track.
        self._active = tuple(
            _Track(item.track_id, frame.frame_id, item.observation)
            for item in assignments
            if item.observation.reusable
        )
        return TrackedFrame(
            frame.frame_id, tuple(assignments), frame.requires_full_quality, False,
        )
