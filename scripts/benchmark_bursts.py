"""Benchmark independent or burst identification on an authorized local manifest."""

import argparse
import asyncio
import hashlib
import json
import platform
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from wild_catalog.benchmarking.evaluation import Observation
from wild_catalog.benchmarking.manifest import Frame, load_manifest
from wild_catalog.benchmarking.metrics import Metrics
from wild_catalog.benchmarking.runner import run_reference


def _args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--split", choices=("development", "holdout"), default="holdout")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--mode", choices=("independent", "burst"), default="independent")
    parser.add_argument("--window-size", type=int, default=16)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--iou-threshold", type=float, default=0.5)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    if (
        args.repeat < 1 or args.top_k < 1 or not 0 < args.iou_threshold <= 1
        or not 1 <= args.window_size <= 64
    ):
        parser.error("Invalid repeat, top-k or IoU threshold")
    return args


@contextmanager
def _instrument(pipeline, metrics):
    """Benchmark-only wrappers; do not install these in a serving process.

    Adapter calls count actual inputs at that boundary, not internal model forwards.
    Timings are inclusive and nested; do not add them to compute wall time.
    """
    processing = pipeline._detection_processing_pipeline
    targets = [
        (pipeline._conversion, "process_and_extract_metadata", "conversion"),
        (pipeline._wildlife_detector, "detect", "detector_adapter"),
        (pipeline._detection_deduplicator, "deduplicate", "deduplication"),
        (processing._cropper, "crop", "crop"),
        (processing._classifier, "classify_raw", "classifier_raw_adapter"),
        (processing._taxonomy_service, "enrich_predictions", "taxonomy"),
        (processing._range_prior_service, "generate_prior_mask", "geographic_prior"),
        (processing._logit_conditioner, "apply_geographic_prior", "conditioning"),
    ]
    from wild_catalog.conversion.converters.raw_converter import RawConverter

    targets.append((RawConverter, "convert", "raw_conversion"))
    with ExitStack() as stack:
        for target, method, name in targets:
            if target is None:
                continue
            original = getattr(target, method)

            def wrapped(*args, _original=original, _name=name, **kwargs):
                with metrics.stage(_name):
                    return _original(*args, **kwargs)

            stack.enter_context(patch.object(target, method, wrapped))
        yield


def _git_revision() -> str | None:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _working_tree_digest() -> str | None:
    # Include modified and untracked source files; HEAD alone is misleading
    # during implementation. Do not place source diffs or file paths in reports.
    try:
        files = subprocess.check_output([
            "git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
            "--", "src", "scripts/benchmark_bursts.py", "pyproject.toml", "uv.lock",
        ]).split(b"\x00")
        digest = hashlib.sha256()
        for raw in sorted(set(files) - {b""}):
            path = Path(raw.decode("utf-8"))
            if path.is_file():
                digest.update(raw + b"\x00")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return None


async def _run(args, frames):
    import torch

    from wild_catalog.api.dependencies import get_identify_pipeline
    from wild_catalog.benchmarking.candidate import run_candidate
    from wild_catalog.conversion.representations import RepresentationProvider
    from wild_catalog.core.settings import Settings
    from wild_catalog.core.types import GpsCoordinates
    from wild_catalog.identify_pipeline.identify_command import ExifOverride, IdentifyCommand

    # Prepare durable assets using the repository's preop workflow before this run.
    pipeline = get_identify_pipeline()
    device = torch.device(getattr(pipeline._wildlife_detector, "device", "cpu"))
    if device.type == "cuda":
        def synchronize():
            torch.cuda.synchronize(device)
    elif device.type == "mps":
        synchronize = torch.mps.synchronize
    else:
        def synchronize():
            return None

    input_bytes = 0

    async def identify(frame: Frame):
        async def stream():
            nonlocal input_bytes
            with frame.path.open("rb") as source:
                while chunk := source.read(64 * 1024):
                    input_bytes += len(chunk)
                    yield chunk

        result = await pipeline.execute(
            IdentifyCommand(
                original_filename=frame.path.name,
                image_size_bytes=frame.path.stat().st_size,
                exif_override=ExifOverride(
                    captured_at=frame.captured_at,
                    gps_coordinates=GpsCoordinates(*frame.gps) if frame.gps else None,
                ),
            ),
            stream(),
        )
        return tuple(Observation(
            box=(obj.bounding_box.xmin, obj.bounding_box.ymin,
                 obj.bounding_box.xmax, obj.bounding_box.ymax),
            accepted_taxon_ids=tuple(
                p.canonical_taxon.accepted_id
                if p.canonical_taxon is not None and p.canonical_taxon.namespace == "inaturalist"
                else None
                for p in obj.predictions
            ),
        ) for obj in result.objects)

    runs = []
    for index in range(args.repeat):
        input_bytes = 0
        metrics = Metrics(synchronize=synchronize)
        with _instrument(pipeline, metrics):
            if args.mode == "burst":
                provider = RepresentationProvider(
                    Settings.from_env(), conversion=pipeline._conversion,
                )
                report = run_candidate(
                    frames, provider, pipeline, threshold=args.iou_threshold,
                    top_k=args.top_k, window_size=args.window_size,
                )
            else:
                report = await run_reference(
                    frames, identify, threshold=args.iou_threshold, top_k=args.top_k,
                )
                report["input_bytes"] = input_bytes
                report["full_asset_requests"] = len(frames)
        report["trial"] = index + 1
        report["cache_state"] = "initial_trial" if index == 0 else "reused_pipeline"
        report["stage_metrics"] = {
            "inclusive_duration_ns": metrics.duration_ns,
            "adapter_calls": metrics.calls,
            "adapter_inputs": metrics.inputs,
            "errors": metrics.errors,
        }
        runs.append(report)
    return {"device": str(device), "torch_version": torch.__version__, "runs": runs}


def main():
    args = _args()
    frames = tuple(frame for frame in load_manifest(args.manifest) if frame.split == args.split)
    if not frames:
        raise SystemExit("No frames in requested split")
    report = {
        "schema_version": 1,
        "mode": args.mode,
        "split": args.split,
        "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "git_revision": _git_revision(),
        "working_tree_sha256": _working_tree_digest(),
        "python_version": platform.python_version(),
        "platform": platform.system(),
        "frame_count": len(frames),
        "validation_only": args.validate_only,
    }
    if args.validate_only:
        missing = sum(not frame.path.is_file() for frame in frames)
        missing_previews = sum(
            frame.preview_path is not None and not frame.preview_path.is_file()
            for frame in frames
        )
        if missing or missing_previews:
            raise SystemExit(
                f"Missing source files: {missing}; missing declared previews: {missing_previews}"
            )
        report["declared_preview_count"] = sum(frame.preview_path is not None for frame in frames)
    else:
        report.update(asyncio.run(_run(args, frames)))
    # Exclusive creation prevents silently overwriting a frozen baseline.
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    main()
