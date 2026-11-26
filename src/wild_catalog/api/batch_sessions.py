"""Bounded, ephemeral upload sessions for batch identification.

A session is scoped by a separate secret token, never by its URL alone.
Single-worker in-process state is intentional; durable jobs are WC-F042.
"""

import asyncio
import errno
import hashlib
import logging
import secrets
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PIL import Image

from wild_catalog.burst.pipeline import BurstMetrics, BurstWindow
from wild_catalog.burst.review_regions import ReviewRegions
from wild_catalog.conversion.representations import RepresentationProvider
from wild_catalog.core.errors import BadRequestError, PayloadTooLargeError, WildCatalogError
from wild_catalog.identify_pipeline.batch_models import (
    AssetRequest,
    BatchFrameResult,
    BatchManifest,
    BatchObject,
    BatchOperationCounts,
    BatchProgress,
    FrameSpec,
    RepresentationSpec,
)
from wild_catalog.identify_pipeline.batch_pipeline import IndependentBatchPipeline
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline
from wild_catalog.identify_pipeline.review_images import encode_review_crop

logger = logging.getLogger(__name__)


class BatchNotFoundError(WildCatalogError):
    code = "batch_not_found"
    message = "Batch not found or expired."
    status_code = 404


class ReviewImageUnavailableError(WildCatalogError):
    code = "review_image_unavailable"
    message = "Review image unavailable."
    status_code = 404


class BatchConflictError(WildCatalogError):
    code = "batch_conflict"
    message = "Batch operation conflicts with current state."
    status_code = 409


class BatchCapacityError(WildCatalogError):
    code = "batch_capacity"
    message = "Batch session capacity reached. Retry later."
    status_code = 503


class BatchStorageError(WildCatalogError):
    code = "batch_storage_low"
    message = "Insufficient disk space for safe processing; saved archives are retained."
    status_code = 507


@dataclass(frozen=True, slots=True)
class BatchLimits:
    window: int = 4
    burst_window: int = 16
    max_sessions: int = 8
    max_total_bytes: int = 32_000_000_000
    idle_seconds: float = 900
    upload_timeout_seconds: float = 120
    max_review_bytes: int = 64 * 1024 * 1024
    max_review_images: int = 2048
    min_free_bytes: int = 0


@dataclass(frozen=True, slots=True)
class StoredAsset:
    path: Path
    size: int
    digest: str


@dataclass(slots=True)
class BatchSession:
    batch_id: str
    token: str
    manifest: BatchManifest
    directory: TemporaryDirectory
    max_upload_bytes: int
    limits: BatchLimits
    touched_at: float
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    results: list[BatchFrameResult] = field(default_factory=list)
    assets: dict[tuple[str, str], StoredAsset] = field(default_factory=dict)
    unavailable: set[tuple[str, str]] = field(default_factory=set)
    received_bytes: int = 0
    burst: BurstWindow | None = None
    burst_totals: BurstMetrics = field(default_factory=BurstMetrics)
    review_images: dict[tuple[str, int], bytes] = field(default_factory=dict)
    review_bytes: int = 0
    review_regions: ReviewRegions = field(default_factory=ReviewRegions)
    detection_evidence: list[dict[str, object]] = field(default_factory=list)
    evidence_crop_dir: Path | None = None
    final_evidence: dict[str, dict[str, object]] = field(default_factory=dict)

    def check_storage(self, path: Path, required: int = 0) -> int:
        # Check the existing parent for an archive directory not yet created.
        while not path.exists():
            path = path.parent
        free = shutil.disk_usage(path).free
        if free < self.limits.min_free_bytes + required:
            logger.warning("Batch %s stopped: free=%d required=%d reserve=%d",
                           self.batch_id, free, required, self.limits.min_free_bytes)
            raise BatchStorageError()
        return free

    def retain_final_evidence(self, result: BatchFrameResult, image: Image.Image) -> None:
        if self.evidence_crop_dir is not None:
            directory = self.evidence_crop_dir
            directory.mkdir(parents=True, exist_ok=True)
            # Use server-generated sequential names, never client identifiers as paths.
            prefix = f"final-{len(self.final_evidence):04d}"
            frame_name = f"{prefix}-frame.jpg"
            context = encode_review_crop(image, (0, 0, image.width, image.height))
            if context is not None:
                (directory / frame_name).write_bytes(context)
            objects = []
            for index, obj in enumerate(result.objects, start=1):
                name = f"{prefix}-{index:03d}.jpg"
                crop = encode_review_crop(image, obj.bounding_box)
                if crop is not None:
                    (directory / name).write_bytes(crop)
                objects.append({
                    "object_index": index,
                    "bounding_box": list(obj.bounding_box),
                    "crop_file": name if crop is not None else None,
                })
            self.final_evidence[result.frame_id] = {
                "coordinate_space": result.coordinate_space,
                "frame_image": frame_name if context is not None else None,
                "objects": objects,
            }
        self.retain_review_images(result, image)

    def record_evidence(self, entry: dict[str, object], image: Image.Image) -> None:
        detections = entry.get("detections")
        if self.evidence_crop_dir is not None and isinstance(detections, list):
            self.evidence_crop_dir.mkdir(parents=True, exist_ok=True)
            context_name = f"{len(self.detection_evidence):06d}-frame.jpg"
            context = encode_review_crop(image, (0, 0, image.width, image.height))
            if context is not None:
                (self.evidence_crop_dir / context_name).write_bytes(context)
                entry["frame_image"] = context_name
            else:
                entry["frame_image"] = None
            for index, detection in enumerate(detections):
                name = f"{len(self.detection_evidence):06d}-{index:03d}.jpg"
                crop = encode_review_crop(image, tuple(detection["bounding_box"]))
                if crop is not None:
                    (self.evidence_crop_dir / name).write_bytes(crop)
                    detection["crop_file"] = name
                else:
                    detection["crop_file"] = None
        self.detection_evidence.append(entry)

    def window(self) -> tuple[FrameSpec, ...]:
        start = len(self.results)
        size = (
            self.limits.burst_window if self.manifest.execution_mode == "burst"
            else self.limits.window
        )
        return self.manifest.frames[start:start + size]

    @staticmethod
    def _key(request: AssetRequest) -> tuple[str, str]:
        return request.frame_id, request.representation_id

    def _ready(self, request: AssetRequest) -> bool:
        key = self._key(request)
        return key in self.assets or key in self.unavailable

    def _read(self, request: AssetRequest) -> bytes | None:
        asset = self.assets.get(self._key(request))
        if asset is None:
            return None
        return asset.path.read_bytes()

    def _ensure_burst(self) -> None:
        if self.burst is None and self.window():
            self.burst = BurstWindow(
                self.window(),
                min_detection_confidence=self.manifest.burst_min_detection_confidence,
                min_crop_detail=self.manifest.burst_min_crop_detail,
                evidence_sink=(
                    self.record_evidence if self.manifest.archive_evidence else None
                ),
                review_regions=(
                    self.review_regions
                    if self.manifest.include_review_images or self.manifest.include_review_groups
                    else None
                ),
                review_sink=(
                    self.retain_final_evidence
                    if self.manifest.include_review_images or self.manifest.archive_evidence
                    else None
                ),
            )

    def retain_review_images(self, result: BatchFrameResult, image: Image.Image) -> None:
        if not self.manifest.include_review_images:
            return
        for index, obj in enumerate(result.objects, start=1):
            if (
                len(self.review_images) >= self.limits.max_review_images
                or self.review_bytes >= self.limits.max_review_bytes
            ):
                break
            key = (result.frame_id, index)
            if key in self.review_images:
                continue
            try:
                data = encode_review_crop(image, obj.bounding_box)
                if (
                    data is not None
                    and self.review_bytes + len(data) <= self.limits.max_review_bytes
                ):
                    self.review_images[key] = data
                    self.review_bytes += len(data)
            except Exception as exc:
                # Optional review evidence must not change the inference result.
                logger.info("Review crop unavailable: %s", type(exc).__name__)

    def review_image(
        self, frame_id: str, object_index: int,
    ) -> tuple[bytes, BatchFrameResult, BatchObject]:
        if len(self.results) != len(self.manifest.frames):
            raise BatchConflictError("Review requires finalized batch results.")
        data = self.review_images.get((frame_id, object_index))
        if data is None:
            raise ReviewImageUnavailableError()
        result = next((item for item in self.results if item.frame_id == frame_id), None)
        if result is None or not 1 <= object_index <= len(result.objects):
            raise ReviewImageUnavailableError()
        return data, result, result.objects[object_index - 1]

    @staticmethod
    def _sum_metrics(first: BurstMetrics, second: BurstMetrics) -> BurstMetrics:
        return BurstMetrics(
            preview_decode_attempts=first.preview_decode_attempts + second.preview_decode_attempts,
            reduced_preview_decodes=first.reduced_preview_decodes + second.reduced_preview_decodes,
            full_decode_attempts=first.full_decode_attempts + second.full_decode_attempts,
            detector_inputs=first.detector_inputs + second.detector_inputs,
            classifier_inputs=first.classifier_inputs + second.classifier_inputs,
            reused_classifier_inputs=(
                first.reused_classifier_inputs + second.reused_classifier_inputs
            ),
            fallback_frames=first.fallback_frames + second.fallback_frames,
        )

    def _requested(self) -> tuple[AssetRequest, ...]:
        if self.manifest.execution_mode == "burst":
            self._ensure_burst()
            if self.burst is None:
                return ()
            return self.burst.progress().requested
        return tuple(
            AssetRequest(
                frame_id=frame.frame_id,
                representation_id=frame.full_spec().representation_id,
                role="full",
            )
            for frame in self.window()
        )

    def progress(self) -> BatchProgress:
        requests = tuple(request for request in self._requested() if not self._ready(request))
        provisional: tuple[BatchFrameResult, ...] = ()
        counts = None
        if self.manifest.execution_mode == "burst":
            metrics = self.burst_totals
            if self.burst is not None:
                progress = self.burst.progress()
                provisional = progress.results
                metrics = self._sum_metrics(metrics, progress.metrics)
            counts = BatchOperationCounts(
                received_bytes=self.received_bytes,
                preview_decode_attempts=metrics.preview_decode_attempts,
                reduced_preview_decodes=metrics.reduced_preview_decodes,
                full_decode_attempts=metrics.full_decode_attempts,
                detector_inputs=metrics.detector_inputs,
                classifier_inputs=metrics.classifier_inputs,
                reused_classifier_inputs=metrics.reused_classifier_inputs,
                fallback_frames=metrics.fallback_frames,
            )
        return BatchProgress(
            batch_id=self.batch_id,
            status="completed" if len(self.results) == len(self.manifest.frames) else "need_input",
            requested=requests,
            results=tuple(self.results) + provisional,
            provisional_frame_ids=tuple(item.frame_id for item in provisional),
            operation_counts=counts,
        )

    def _spec(self, frame_id: str, representation_id: str) -> RepresentationSpec:
        key = (frame_id, representation_id)
        if (
            key not in self.assets and key not in self.unavailable
            and not any(self._key(item) == key for item in self._requested())
        ):
            raise BatchConflictError("Representation was not requested.")
        for frame in self.manifest.frames:
            if frame.frame_id == frame_id:
                for spec in frame.representations:
                    if spec.representation_id == representation_id:
                        return spec
        raise BatchConflictError("Representation was not requested.")

    async def upload(
        self,
        frame_id: str,
        representation_id: str,
        chunks: AsyncIterator[bytes],
    ) -> BatchProgress:
        spec = self._spec(frame_id, representation_id)
        key = (frame_id, representation_id)
        if key in self.unavailable:
            raise BatchConflictError("Representation was declared unavailable.")
        existing = self.assets.get(key)
        self.check_storage(
            Path(self.directory.name),
            0 if existing is not None else spec.byte_count or self.max_upload_bytes,
        )
        path = Path(self.directory.name) / secrets.token_hex(16)
        size = 0
        digest = hashlib.sha256()
        try:
            async with asyncio.timeout(self.limits.upload_timeout_seconds):
                with path.open("xb") as output:
                    async for chunk in chunks:
                        size += len(chunk)
                        if size > self.max_upload_bytes:
                            raise PayloadTooLargeError(self.max_upload_bytes)
                        if existing is None:
                            if self.received_bytes + size > self.limits.max_total_bytes:
                                raise PayloadTooLargeError(self.limits.max_total_bytes)
                            output.write(chunk)
                        digest.update(chunk)
            sha = digest.hexdigest()
            if size == 0:
                raise BadRequestError("Empty representation.")
            if spec.byte_count is not None and size != spec.byte_count:
                raise BadRequestError("Representation size does not match manifest.")
            if spec.sha256 is not None and sha != spec.sha256:
                raise BadRequestError("Representation digest does not match manifest.")
            if existing is not None:
                if existing.digest != sha or existing.size != size:
                    raise BatchConflictError("Conflicting representation retry.")
            else:
                self.assets[key] = StoredAsset(path, size, sha)
                self.received_bytes += size
            return self.progress()
        except TimeoutError as exc:
            raise BadRequestError("Representation upload timed out.") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise BatchStorageError() from exc
            raise
        finally:
            # A successfully stored asset is retained until processing; all
            # partial uploads, conflicting retries and duplicates are removed.
            if key not in self.assets or self.assets[key].path != path:
                path.unlink(missing_ok=True)

    def mark_unavailable(self, frame_id: str, representation_id: str) -> BatchProgress:
        self._spec(frame_id, representation_id)
        key = (frame_id, representation_id)
        if key in self.assets:
            raise BatchConflictError("Representation has already been uploaded.")
        self.unavailable.add(key)
        return self.progress()

    def advance(self, pipeline: IndependentBatchPipeline) -> BatchProgress:
        current = self.window()
        if any(not self._ready(request) for request in self._requested()):
            return self.progress()
        for frame in current:
            key = (frame.frame_id, frame.full_spec().representation_id)
            if key in self.unavailable:
                result = pipeline.failed(frame, "representation_unavailable")
            else:
                stored = self.assets[key]
                try:
                    result = pipeline.process_frame(frame, stored.path.read_bytes())
                except OSError:
                    result = pipeline.failed(frame, "representation_unavailable")
                finally:
                    stored.path.unlink(missing_ok=True)
            self.results.append(result)
        return self.progress()

    def advance_burst(
        self, pipeline: IdentifyPipeline, provider: RepresentationProvider,
    ) -> BatchProgress:
        self._ensure_burst()
        if self.burst is None:
            return self.progress()
        progress = self.burst.advance(self._read, self._ready, provider, pipeline)
        if progress.completed:
            self.results.extend(progress.results)
            self.burst_totals = self._sum_metrics(self.burst_totals, progress.metrics)
            frame_ids = {frame.frame_id for frame in self.burst.frames}
            # Keep only digest/size receipts to support idempotent upload retries.
            for key, stored in self.assets.items():
                if key[0] in frame_ids:
                    stored.path.unlink(missing_ok=True)
            self.burst = None
        return self.progress()

    def close(self) -> None:
        self.review_images.clear()
        self.review_bytes = 0
        self.review_regions.break_sequence()
        self.directory.cleanup()


class BatchStore:
    def __init__(
        self,
        limits: BatchLimits | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.limits = limits or BatchLimits()
        if (
            self.limits.window < 1 or self.limits.max_sessions < 1
            or not 1 <= self.limits.burst_window <= 64
            or self.limits.max_total_bytes < 1 or self.limits.idle_seconds <= 0
            or self.limits.upload_timeout_seconds <= 0
            or self.limits.max_review_bytes < 1 or self.limits.max_review_images < 1
            or self.limits.min_free_bytes < 0
        ):
            raise ValueError("Batch limits must be positive.")
        self._clock = clock
        self._sessions: dict[str, BatchSession] = {}

    def create(self, manifest: BatchManifest, max_upload_bytes: int) -> BatchSession:
        self.expire()
        if len(self._sessions) >= self.limits.max_sessions:
            raise BatchCapacityError()
        declared = [
            spec.byte_count or 0
            for frame in manifest.frames
            for spec in frame.representations
            if manifest.execution_mode == "burst" or spec.role == "full"
        ]
        if any(size > max_upload_bytes for size in declared):
            raise PayloadTooLargeError(max_upload_bytes)
        if manifest.execution_mode == "independent" and sum(declared) > self.limits.max_total_bytes:
            raise PayloadTooLargeError(self.limits.max_total_bytes)
        batch = BatchSession(
            batch_id=secrets.token_hex(16),
            token=secrets.token_urlsafe(32),
            manifest=manifest,
            directory=TemporaryDirectory(prefix="wildcatalog-batch-"),
            max_upload_bytes=max_upload_bytes,
            limits=self.limits,
            touched_at=self._clock(),
        )
        self._sessions[batch.batch_id] = batch
        return batch

    @asynccontextmanager
    async def lease(self, batch_id: str, token: str) -> AsyncIterator[BatchSession]:
        self.expire()
        batch = self._sessions.get(batch_id)
        if batch is None or not secrets.compare_digest(batch.token.encode(), token.encode()):
            raise BatchNotFoundError()
        if batch.lock.locked():
            raise BatchConflictError("Batch already has an active operation.")
        async with batch.lock:
            batch.touched_at = self._clock()
            try:
                yield batch
            finally:
                batch.touched_at = self._clock()

    def remove(self, batch: BatchSession) -> None:
        self._sessions.pop(batch.batch_id, None)
        batch.close()

    def expire(self) -> None:
        now = self._clock()
        for batch in tuple(self._sessions.values()):
            if not batch.lock.locked() and now - batch.touched_at >= self.limits.idle_seconds:
                self.remove(batch)

    def close(self) -> None:
        for batch in tuple(self._sessions.values()):
            self.remove(batch)
