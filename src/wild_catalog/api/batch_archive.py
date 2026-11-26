"""Durable metadata snapshots for explicitly archived batch experiments."""

import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from wild_catalog.api.batch_sessions import BatchSession
from wild_catalog.core.settings import Settings
from wild_catalog.identify_pipeline.batch_models import BatchProgress
from wild_catalog.species_classifier.classifier import DEFAULT_MODEL_NAME
from wild_catalog.wildlife_detection.detector import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MODEL_VERSION,
)


def archive_batch(
    directory: Path, batch: BatchSession, progress: BatchProgress, settings: Settings,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{batch.batch_id}.json"
    payload = {
        "schema_version": 1,
        "recorded_at": datetime.now(UTC).isoformat(),
        "crop_detail_algorithm": "local_gradient_v1",
        "detector_stage": "post_model_floor_and_deduplication",
        "detector_model": DEFAULT_MODEL_VERSION,
        "detector_model_floor": DEFAULT_CONFIDENCE_THRESHOLD,
        "classifier_model": DEFAULT_MODEL_NAME,
        "classifier_stage": "conditioned_top_k",
        "classifier_top_k": settings.species_classifier_top_k,
        "range_prior_epsilon": settings.prior_epsilon,
        "logit_conditioning_gamma": settings.logit_conditioning_gamma,
        "logit_conditioning_epsilon": settings.logit_conditioning_epsilon,
        "manifest": batch.manifest.model_dump(mode="json"),
        "progress": progress.model_dump(mode="json"),
        "asset_receipts": [
            {"frame_id": key[0], "representation_id": key[1],
             "sha256": asset.digest, "byte_count": asset.size}
            for key, asset in batch.assets.items()
        ] + [
            {"frame_id": key[0], "representation_id": key[1],
             "sha256": asset.digest, "byte_count": asset.size}
            for key, asset in batch.local_receipts.items() if key not in batch.assets
        ],
        "unavailable_assets": sorted(batch.unavailable),
        "crop_directory": f"{batch.batch_id}-crops",
        "final_evidence": batch.final_evidence,
        "detector_attempts": [
            item for item in batch.detection_evidence if item["kind"] == "detection"
        ],
        "classifier_attempts": [
            item for item in batch.detection_evidence if item["kind"] == "classification"
        ],
    }
    temporary = None
    try:
        with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            output.write((json.dumps(payload, indent=2, allow_nan=False) + "\n").encode())
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
