"""Candidate region groups for human review only, independent of taxon reuse.

Weak and overlapping detections are kept, not suppressed. Every member must
be shown to the photographer before any group decision. State is bounded and
contains only metadata and compact descriptors, never image pixels.
"""

import logging
from dataclasses import dataclass

from wild_catalog.burst.grouping import GroupingPolicy, group_frames
from wild_catalog.burst.previews import PreviewFeatures, preview_distance
from wild_catalog.burst.tracking import appearance_distance, box_iou, center_distance
from wild_catalog.burst.verification import NormalizedBox, SubjectObservation
from wild_catalog.identify_pipeline.batch_models import FrameSpec

logger = logging.getLogger(__name__)


def _containment(a: NormalizedBox, b: NormalizedBox) -> float:
    overlap = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0.0, min(a[3], b[3]) - max(a[1], b[1]),
    )
    area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return overlap / area if area > 0 else 0.0


def _edges(observation: SubjectObservation) -> frozenset[int]:
    box = observation.normalized_box
    return frozenset(i for i, v in enumerate(box) if v == (0.0 if i < 2 else 1.0))


def _edge_review(observation: SubjectObservation) -> bool:
    # A detector box can land exactly on the image boundary without requiring
    # numerical clipping. Treat weak boundary observations consistently.
    return observation.geometry_clipped or (
        not observation.reusable and bool(_edges(observation))
    )


def _clipped_match(a: SubjectObservation, b: SubjectObservation) -> bool:
    """Strict manual-review association, never reusable species evidence."""
    return (
        _edge_review(a) and _edge_review(b) and bool(_edges(a) & _edges(b))
        and a.detection.class_id == b.detection.class_id
        and center_distance(a.normalized_box, b.normalized_box) <= 0.05
        and box_iou(a.normalized_box, b.normalized_box) >= 0.7
        and appearance_distance(a, b) <= 0.06
    )


def _related(a: SubjectObservation, b: SubjectObservation) -> bool:
    if _edge_review(a) or _edge_review(b):
        return False
    first, second = a.normalized_box, b.normalized_box
    distance = center_distance(first, second)
    # Nested boxes are review candidates, not proof of individual identity.
    # The reviewer sees both crops, even when the detector classes differ.
    if distance <= 0.08 and _containment(first, second) >= 0.85:
        return True
    return (
        distance <= 0.08 and box_iou(first, second) >= 0.45
        and appearance_distance(a, b) <= 0.09
    ) or _strong_motion_match(a, b)


def _strong_motion_match(a: SubjectObservation, b: SubjectObservation) -> bool:
    """A larger adjacent displacement needs stronger subject evidence."""
    return (
        not _edge_review(a) and not _edge_review(b)
        and a.detection.class_id == b.detection.class_id
        and center_distance(a.normalized_box, b.normalized_box) <= 0.12
        and box_iou(a.normalized_box, b.normalized_box) >= 0.55
        and appearance_distance(a, b) <= 0.09
    )


@dataclass(slots=True)
class _Region:
    identifier: str
    recent: list[SubjectObservation]
    last_index: int
    track_ids: set[str]


class ReviewRegions:
    """Group related detections across upload windows within one capture scene."""

    def __init__(self) -> None:
        # Manual encounter grouping is deliberately independent of the shorter
        # inference windows. Preserve scene and adjacent-time checks.
        self._policy = GroupingPolicy(max_gap_seconds=3.0, max_span_seconds=120.0)
        self.last_boundary: str | None = None
        self._dimensions: tuple[int, int] | None = None
        self._next_id = 1
        self._index = 0
        self._anchor: FrameSpec | None = None
        self._previous: FrameSpec | None = None
        self._features: dict[str, PreviewFeatures] = {}
        self._space: str | None = None
        self._regions: list[_Region] = []

    def break_sequence(self) -> None:
        self._anchor = self._previous = None
        self._features.clear()
        self._regions.clear()
        self._space = None
        self._dimensions = None

    def advance(
        self,
        frame: FrameSpec,
        feature: PreviewFeatures | None,
        space: str,
        observations: tuple[SubjectObservation, ...],
        *,
        dimensions: tuple[int, int] | None = None,
        track_ids: tuple[str | None, ...] | None = None,
    ) -> tuple[str | None, ...]:
        self._index += 1
        self.last_boundary = None
        if feature is None:
            self.last_boundary = "missing_preview"
            self.break_sequence()
            return (None,) * len(observations)
        if self._anchor is not None and self._previous is not None:
            context = tuple(dict.fromkeys(
                item.frame_id for item in (self._anchor, self._previous, frame)
            ))
            specs = {item.frame_id: item for item in (self._anchor, self._previous, frame)}
            features = {**self._features, frame.frame_id: feature}
            # Keep hard metadata and elapsed-time boundaries even when the
            # photographer pans. Evaluate spatial continuity separately.
            adjacent = group_frames((self._previous, frame), features, self._policy)
            from_anchor = group_frames(
                tuple(specs[key] for key in context),
                features,
                GroupingPolicy(max_gap_seconds=120.0, max_span_seconds=120.0,
                               max_preview_distance=1.0),
            )
            compatible = self._space == space or (
                dimensions is not None and self._dimensions is not None
                and abs(
                    (dimensions[0] / dimensions[1])
                    / (self._dimensions[0] / self._dimensions[1]) - 1
                ) <= 0.05
                and self._previous.develop_id == frame.develop_id
            )
            adjacent_reason = adjacent[-1].start_reason if len(adjacent) != 1 else None
            anchor_reason = from_anchor[-1].start_reason if len(from_anchor) != 1 else None
            previous_feature = self._features[self._previous.frame_id]
            anchor_feature = self._features[self._anchor.frame_id]
            # Only an unambiguous, consecutive, strong subject match may
            # bridge a moderate scene change or drift away from the anchor.
            # This is review grouping only; it never enables taxon reuse.
            motion = (
                compatible and len(observations) == 1 and len(self._regions) == 1
                and self._regions[0].last_index == self._index - 1
                and len(self._regions[0].recent) == 1
                and preview_distance(previous_feature, feature) <= 0.25
                and _strong_motion_match(self._regions[0].recent[0], observations[0])
            )
            if adjacent_reason == "scene_change" and motion:
                adjacent_reason = None
            if (
                adjacent_reason is None and anchor_reason is None
                and preview_distance(anchor_feature, feature) > self._policy.max_preview_distance
                and not motion
            ):
                anchor_reason = "scene_change"
            if adjacent_reason or anchor_reason or not compatible:
                self.last_boundary = adjacent_reason or anchor_reason or "representation_change"
                self.break_sequence()
        if self._anchor is None:
            self._anchor = frame
            self.last_boundary = self.last_boundary or "first_frame"
        same_space = self._space == space
        self._previous = frame
        self._space = space
        self._dimensions = dimensions
        self._features = {
            self._anchor.frame_id: self._features.get(self._anchor.frame_id, feature),
            frame.frame_id: feature,
        }
        self._regions = [
            region for region in self._regions
            if self._index - region.last_index <= 3
            and (same_space or not region.identifier.startswith("edge-region-"))
        ]
        # Compute reciprocal uniqueness against the pre-frame state, so a
        # candidate consumed earlier in the same frame cannot hide ambiguity.
        edge_candidates = {
            index: [
                region for region in self._regions
                if region.identifier.startswith("edge-region-")
                and region.last_index < self._index
                and len(region.recent) == 1
                and _clipped_match(region.recent[0], obs)
            ]
            for index, obs in enumerate(observations) if _edge_review(obs)
        }
        ambiguous = {
            region.identifier
            for candidates in edge_candidates.values() for region in candidates
            if len(candidates) != 1 or sum(
                any(other.identifier == region.identifier for other in matches)
                for matches in edge_candidates.values()
            ) != 1
        }
        self._regions = [
            region for region in self._regions if region.identifier not in ambiguous
        ]
        ids: list[str | None] = []
        for index, obs in enumerate(observations):
            track_id = track_ids[index] if track_ids is not None else None
            # Edge regions are manual-only. Bridge up to two missing
            # detections within the same representation, but never merge them
            # with an ordinary region or use inference-track identity.
            if _edge_review(obs):
                candidates = [
                    region for region in edge_candidates[index]
                    if region.identifier not in ambiguous
                ]
                if len(candidates) == 1:
                    region = candidates[0]
                    region.recent = [obs]
                    region.last_index = self._index
                else:
                    region = _Region(f"edge-region-{self._next_id}", [obs], self._index, set())
                    self._next_id += 1
                    self._regions.append(region)
                ids.append(region.identifier)
                continue
            # Preserve an existing inference track before considering looser
            # human-review associations with other nearby regions.
            known = [
                region for region in self._regions
                if track_id is not None and track_id in region.track_ids
            ]
            candidates = known or [
                region for region in self._regions
                if any(
                    _related(other, obs) for other in region.recent
                    if region.last_index != self._index
                    or (
                        center_distance(other.normalized_box, obs.normalized_box) <= 0.08
                        and _containment(other.normalized_box, obs.normalized_box) >= 0.85
                    )
                )
            ]
            if len(candidates) == 1:
                region = candidates[0]
                if region.last_index != self._index:
                    region.recent = []
                region.recent.append(obs)
                region.last_index = self._index
            else:
                # Ambiguous associations are not silently merged.
                reason = "region_ambiguous" if candidates else "region_no_match"
                if self._regions and self.last_boundary is None:
                    self.last_boundary = reason
                region = _Region(f"region-{self._next_id}", [obs], self._index, set())
                logger.debug(
                    "Review region %s created: frame=%s reason=%s candidates=%s",
                    region.identifier, frame.frame_id, self.last_boundary or reason,
                    [candidate.identifier for candidate in candidates],
                )
                self._next_id += 1
                self._regions.append(region)
            if track_id is not None:
                region.track_ids.add(track_id)
            ids.append(region.identifier)
        return tuple(ids)
