"""Compare finalized burst results in explicitly annotated representation spaces."""

from collections.abc import Sequence
from dataclasses import asdict
from time import perf_counter_ns

from wild_catalog.benchmarking.evaluation import Counts, Observation, evaluate, match_geometry
from wild_catalog.benchmarking.manifest import Frame
from wild_catalog.burst.pipeline import BurstWindow
from wild_catalog.conversion.representations import RepresentationProvider
from wild_catalog.identify_pipeline.batch_models import (
    AssetRequest,
    BatchFrameResult,
    FrameSpec,
    RepresentationSpec,
)
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline


def frame_spec(frame: Frame) -> FrameSpec:
    representations = [
        RepresentationSpec(
            representation_id="full", role="full", filename=frame.path.name,
        ),
    ]
    if frame.preview_path is not None:
        representations.append(RepresentationSpec(
            representation_id="preview", role="preview", filename=frame.preview_path.name,
        ))
    return FrameSpec(
        frame_id=frame.frame_id,
        source_id=frame.frame_id,
        camera_id=frame.camera_id,
        session_id=frame.session_id,
        burst_id=frame.burst_id,
        captured_at=frame.captured_at,
        fractional_digits=frame.fractional_digits,
        gps={"latitude": frame.gps[0], "longitude": frame.gps[1]} if frame.gps else None,
        gps_absent=frame.gps_absent,
        representations=tuple(representations),
    )


def score_results(
    frames: Sequence[Frame],
    results: Sequence[BatchFrameResult],
    *,
    threshold: float,
    top_k: int,
) -> dict:
    if [frame.frame_id for frame in frames] != [result.frame_id for result in results]:
        raise ValueError("Final results must correspond to every manifest frame in order")
    totals = Counts()
    records = []
    associations: dict[str, set[tuple[str, str]]] = {}
    encounter_counts: dict[str, Counts] = {}
    seen_tracks: set[tuple[str, str]] = set()
    new_subjects = missed_new_subjects = 0
    propagated = wrong_taxon = unknown_truth = false_presence = review = 0
    for frame, result in zip(frames, results, strict=True):
        truth = frame.subjects
        if result.coordinate_space == "preview:supplied_preview":
            if frame.preview_subjects is None:
                raise ValueError("Missing ground truth in preview coordinates")
            truth = frame.preview_subjects
        elif result.coordinate_space != "full:full_quality" and result.status != "failed":
            raise ValueError("Unknown result coordinate space")
        if result.status != "failed":
            if result.width is None or result.height is None:
                raise ValueError("Missing result dimensions")
            if any(
                annotation.box[2] > result.width or annotation.box[3] > result.height
                for annotation in truth
            ):
                raise ValueError("Ground truth exceeds analyzed pixel dimensions")
        observations = tuple(
            Observation(obj.bounding_box, tuple(
                p.canonical_taxon_id if p.canonical_namespace == "inaturalist" else None
                for p in obj.predictions
            ))
            for obj in result.objects
        )
        counts = evaluate(truth, observations, threshold=threshold, top_k=top_k)
        totals += counts
        matches = match_geometry(truth, observations, threshold=threshold)
        encounter_counts[frame.encounter_id] = (
            encounter_counts.get(frame.encounter_id, Counts()) + counts
        )
        matched = set(matches.values())
        new_indexes = [
            index for index, annotation in enumerate(truth)
            if (frame.encounter_id, annotation.track_id) not in seen_tracks
        ]
        missed = sum(index not in matched for index in new_indexes)
        new_subjects += len(new_indexes)
        missed_new_subjects += missed
        seen_tracks.update((frame.encounter_id, item.track_id) for item in truth)
        for index, obj in enumerate(result.objects):
            review += int(obj.review_required)
            annotation = truth[matches[index]] if index in matches else None
            if annotation is not None and obj.track_id is not None:
                associations.setdefault(obj.track_id, set()).add(
                    (frame.encounter_id, annotation.track_id),
                )
            if obj.identification_provenance == "propagated":
                propagated += 1
                if annotation is None:
                    false_presence += 1
                elif annotation.accepted_taxon_id is None:
                    unknown_truth += 1
                elif (
                    not observations[index].accepted_taxon_ids
                    or observations[index].accepted_taxon_ids[0] != annotation.accepted_taxon_id
                ):
                    wrong_taxon += 1
        records.append({
            "frame_id": frame.frame_id,
            "error_type": result.error_code,
            "status": result.status,
            "counts": asdict(counts),
            "new_subjects": len(new_indexes),
            "missed_new_subjects": missed,
        })
    return {
        "counts": asdict(totals),
        "rates": totals.rates(),
        "new_subjects": new_subjects,
        "missed_new_subjects": missed_new_subjects,
        "encounters": {
            key: {"counts": asdict(value), "rates": value.rates()}
            for key, value in encounter_counts.items()
        },
        "frame_count": len(frames),
        "failed_frames": sum(result.status == "failed" for result in results),
        "propagated_objects": propagated,
        "propagated_wrong_taxon": wrong_taxon,
        "propagated_unknown_truth": unknown_truth,
        "propagated_false_presence": false_presence,
        "mixed_truth_tracks": sum(len(items) > 1 for items in associations.values()),
        "review_required_objects": review,
        "frames": records,
    }


def run_candidate(
    frames: Sequence[Frame],
    provider: RepresentationProvider,
    pipeline: IdentifyPipeline,
    *,
    threshold: float = 0.5,
    top_k: int = 5,
    window_size: int = 16,
) -> dict:
    """Run the same sequence engine as HTTP mode, excluding HTTP network overhead.

    Pre-extracted, annotated previews are inputs. Read only requested files.
    The benchmark does not infer camera/burst identity from ground-truth labels.
    """
    if not frames or not 1 <= window_size <= 64:
        raise ValueError("Invalid frames or window size")
    specs = tuple(frame_spec(frame) for frame in frames)
    all_results: list[BatchFrameResult] = []
    totals: dict[str, int] = {}
    bytes_read = 0
    raw_requests = 0
    start = perf_counter_ns()
    first = None
    for offset in range(0, len(frames), window_size):
        selected = frames[offset:offset + window_size]
        window = BurstWindow(specs[offset:offset + window_size])
        by_id = {frame.frame_id: frame for frame in selected}
        paths: dict[tuple[str, str], bytes | None] = {}

        def key(request: AssetRequest) -> tuple[str, str]:
            return request.frame_id, request.representation_id

        def read(request: AssetRequest, assets=paths) -> bytes | None:
            return assets[key(request)]

        def ready(request: AssetRequest, assets=paths) -> bool:
            return key(request) in assets

        progress = window.progress()
        while not progress.completed:
            for request in progress.requested:
                if ready(request):
                    continue
                frame = by_id[request.frame_id]
                path = frame.preview_path if request.role == "preview" else frame.path
                if request.role == "full":
                    raw_requests += 1
                try:
                    content = path.read_bytes() if path is not None else None
                except OSError:
                    content = None
                if content is not None:
                    bytes_read += len(content)
                paths[key(request)] = content
            previous = progress
            progress = window.advance(read, ready, provider, pipeline)
            if progress == previous:
                raise RuntimeError("Benchmark stalled")
            if first is None and progress.completed and any(
                item.status != "failed" for item in progress.results
            ):
                first = perf_counter_ns() - start
        all_results.extend(progress.results)
        for name, value in asdict(progress.metrics).items():
            totals[name] = totals.get(name, 0) + value

    report = score_results(frames, all_results, threshold=threshold, top_k=top_k)
    elapsed = perf_counter_ns() - start
    report.update(
        wall_time_ns=elapsed,
        first_successful_result_ns=first,
        frames_per_second=len(frames) * 1e9 / elapsed if elapsed else None,
        input_bytes=bytes_read,
        full_asset_requests=raw_requests,
        operation_counts=totals,
        iou_threshold=threshold,
        top_k=top_k,
        window_size=window_size,
    )
    return report
