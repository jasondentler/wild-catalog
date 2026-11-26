"""Group manifest-adjacent frames; grouping alone never authorizes label reuse."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite

from wild_catalog.burst.previews import PreviewFeatures, preview_distance
from wild_catalog.identify_pipeline.batch_models import FrameSpec


@dataclass(frozen=True, slots=True)
class GroupingPolicy:
    # Provisional conservative values. Tune on development encounters only.
    max_gap_seconds: float = 1.0
    max_span_seconds: float = 10.0
    max_preview_distance: float = 0.12
    max_group_frames: int = 64

    def __post_init__(self) -> None:
        if (
            not isfinite(self.max_gap_seconds)
            or not isfinite(self.max_span_seconds)
            or not 0 < self.max_gap_seconds <= self.max_span_seconds
            or not 0 <= self.max_preview_distance <= 1
            or self.max_group_frames < 1
        ):
            raise ValueError("Invalid grouping policy")


@dataclass(frozen=True, slots=True)
class BurstGroup:
    frame_ids: tuple[str, ...]
    start_reason: str


def _time_delta(first: FrameSpec, second: FrameSpec) -> float | None:
    earlier, later = first.captured_at, second.captured_at
    if earlier is None or later is None:
        return None
    if (earlier.utcoffset() is None) != (later.utcoffset() is None):
        return None
    return (later - earlier).total_seconds()


def _split_reason(
    anchor: FrameSpec,
    previous: FrameSpec,
    current: FrameSpec,
    previews: Mapping[str, PreviewFeatures],
    group_size: int,
    policy: GroupingPolicy,
) -> str | None:
    if group_size >= policy.max_group_frames:
        return "group_limit"
    if previous.camera_id != current.camera_id or previous.session_id != current.session_id:
        return "camera_or_session_change"
    if previous.burst_id != current.burst_id:
        return "burst_hint_change"

    explicit = current.burst_id is not None
    # Time proximity alone is insufficient. Without an explicit burst hint,
    # require a client-supplied session plus declared subsecond precision.
    # Camera identity is optional; differences in supplied IDs still split.
    if not explicit and current.session_id is None:
        return "missing_sequence_context"
    if previous.source_id == current.source_id:
        # Virtual copies/repeated source IDs are not new capture events.
        return "repeated_source"
    delta = _time_delta(previous, current)
    span = _time_delta(anchor, current)
    if delta is None or span is None:
        return "missing_or_incompatible_timestamp"
    if not explicit and (
        not previous.fractional_digits or not current.fractional_digits
    ):
        return "imprecise_timestamp"
    if delta < 0 or (delta == 0 and not explicit):
        return "ambiguous_order"
    if delta > policy.max_gap_seconds or span > policy.max_span_seconds:
        return "capture_gap"

    first = previews.get(anchor.frame_id)
    last = previews.get(previous.frame_id)
    next_preview = previews.get(current.frame_id)
    if first is None or last is None or next_preview is None:
        return "missing_preview"
    # Compare both adjacent frames and the group anchor to avoid gradual drift
    # chaining unrelated scenes into a single group.
    if max(
        preview_distance(first, next_preview),
        preview_distance(last, next_preview),
    ) > policy.max_preview_distance:
        return "scene_change"
    return None


def group_frames(
    frames: Sequence[FrameSpec],
    previews: Mapping[str, PreviewFeatures],
    policy: GroupingPolicy | None = None,
) -> tuple[BurstGroup, ...]:
    """Preserve manifest order; split rather than reorder ambiguous captures."""
    policy = policy or GroupingPolicy()
    if len({frame.frame_id for frame in frames}) != len(frames):
        raise ValueError("Duplicate frame IDs")
    if not frames:
        return ()
    groups: list[BurstGroup] = []
    anchor = previous = frames[0]
    members = [anchor.frame_id]
    start_reason = "first_frame"
    sources = {anchor.source_id}
    for frame in frames[1:]:
        reason = _split_reason(anchor, previous, frame, previews, len(members), policy)
        if frame.source_id in sources:
            reason = "repeated_source"
        if reason is not None:
            groups.append(BurstGroup(tuple(members), start_reason))
            anchor = frame
            members = []
            sources = set()
            start_reason = reason
        members.append(frame.frame_id)
        sources.add(frame.source_id)
        previous = frame
    groups.append(BurstGroup(tuple(members), start_reason))
    return tuple(groups)
