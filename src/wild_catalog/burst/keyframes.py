"""Select diverse, sharp initial views; not a substitute for subject verification."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite

from wild_catalog.burst.previews import PreviewFeatures, preview_distance


@dataclass(frozen=True, slots=True)
class KeyframePolicy:
    # Initial seed budget only. Tracking/novelty/uncertainty may request more.
    max_initial_frames: int = 3
    min_diversity: float = 0.025

    def __post_init__(self) -> None:
        if (
            self.max_initial_frames < 1
            or not isfinite(self.min_diversity)
            or not 0 <= self.min_diversity <= 1
        ):
            raise ValueError("Invalid keyframe policy")


@dataclass(frozen=True, slots=True)
class Keyframe:
    frame_id: str
    reason: str


def select_keyframes(
    frame_ids: Sequence[str],
    previews: Mapping[str, PreviewFeatures],
    policy: KeyframePolicy | None = None,
) -> tuple[Keyframe, ...]:
    """Pick an initial analysis seed set; missing previews require full analysis."""
    policy = policy or KeyframePolicy()
    if len(set(frame_ids)) != len(frame_ids):
        raise ValueError("Duplicate frame IDs")

    # Missing previews are mandatory fallback, not subject to seed budget.
    mandatory = [Keyframe(fid, "preview_unavailable") for fid in frame_ids if fid not in previews]
    available = [fid for fid in frame_ids if fid in previews]
    if not available:
        return tuple(mandatory)

    # max preserves first manifest occurrence on ties.
    best = max(available, key=lambda fid: previews[fid].sharpness)
    selected = [Keyframe(best, "sharpest_preview")]
    remaining = [fid for fid in available if fid != best]
    while remaining and len(selected) < policy.max_initial_frames:
        distances = {
            fid: min(
                preview_distance(previews[fid], previews[item.frame_id])
                for item in selected
            )
            for fid in remaining
        }
        candidate = max(
            remaining, key=lambda fid: (distances[fid], previews[fid].sharpness),
        )
        if distances[candidate] <= policy.min_diversity:
            break
        selected.append(Keyframe(candidate, "complementary_preview"))
        remaining.remove(candidate)

    return tuple(selected + mandatory)
