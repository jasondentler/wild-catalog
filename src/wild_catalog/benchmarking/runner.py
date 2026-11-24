"""Sequential reference runner. No ML imports; use an injected identify adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from time import perf_counter_ns

from wild_catalog.benchmarking.evaluation import Counts, Observation, evaluate, match_geometry
from wild_catalog.benchmarking.manifest import Frame

Identify = Callable[[Frame], Awaitable[tuple[Observation, ...]]]


async def run_reference(
    frames: tuple[Frame, ...], identify: Identify, *, threshold: float = 0.5, top_k: int = 5,
) -> dict:
    """Report errors separately and include failed frames in recall denominators.

    The caller must ensure annotations and returned boxes use equivalent pixel spaces.
    No absolute paths or exception messages appear in the report.
    """
    if not frames:
        raise ValueError("No frames selected")
    totals = Counts()
    records = []
    seen_tracks: set[tuple[str, str]] = set()
    new_subjects = missed_new_subjects = 0
    encounter_counts: dict[str, Counts] = {}
    start = perf_counter_ns()
    first_result_ns = None
    for frame in frames:
        frame_start = perf_counter_ns()
        error = None
        try:
            observations = await identify(frame)
        except Exception as exc:
            observations = ()
            error = type(exc).__name__
        if error is None and first_result_ns is None:
            first_result_ns = perf_counter_ns() - start
        counts = evaluate(frame.subjects, observations, threshold=threshold, top_k=top_k)
        totals += counts
        encounter_counts[frame.encounter_id] = (
            encounter_counts.get(frame.encounter_id, Counts()) + counts
        )
        matched = set(match_geometry(
            frame.subjects, observations, threshold=threshold,
        ).values())
        new_indexes = [
            index for index, annotation in enumerate(frame.subjects)
            if (frame.encounter_id, annotation.track_id) not in seen_tracks
        ]
        missed = sum(index not in matched for index in new_indexes)
        new_subjects += len(new_indexes)
        missed_new_subjects += missed
        seen_tracks.update((frame.encounter_id, item.track_id) for item in frame.subjects)
        records.append({
            "frame_id": frame.frame_id,
            "duration_ns": perf_counter_ns() - frame_start,
            "error_type": error,
            "counts": asdict(counts),
            "new_subjects": len(new_indexes),
            "missed_new_subjects": missed,
        })
    elapsed = perf_counter_ns() - start
    return {
        "frame_count": len(frames),
        "failed_frames": sum(r["error_type"] is not None for r in records),
        "wall_time_ns": elapsed,
        "first_successful_result_ns": first_result_ns,
        "frames_per_second": len(frames) * 1e9 / elapsed if elapsed else None,
        "iou_threshold": threshold,
        "top_k": top_k,
        "counts": asdict(totals),
        "rates": totals.rates(),
        "new_subjects": new_subjects,
        "missed_new_subjects": missed_new_subjects,
        "encounters": {
            key: {"counts": asdict(value), "rates": value.rates()}
            for key, value in encounter_counts.items()
        },
        "frames": records,
    }
