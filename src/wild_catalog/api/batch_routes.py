"""Manifest API with HTTP upload and optional verified local transport."""

import errno
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import Field

from wild_catalog.api.batch_archive import archive_batch
from wild_catalog.api.batch_sessions import (
    BatchLimits,
    BatchSession,
    BatchStorageError,
    BatchStore,
)
from wild_catalog.api.dependencies import get_identify_pipeline, get_settings
from wild_catalog.api.local_files import LocalFileUnavailableError
from wild_catalog.api.local_tickets import LocalTickets, available
from wild_catalog.api.local_transport import authorized_roots, verify_root
from wild_catalog.conversion.representations import RepresentationProvider
from wild_catalog.core.errors import WildCatalogError
from wild_catalog.core.settings import Settings
from wild_catalog.identify_pipeline.batch_models import BatchManifest, BatchModel, BatchProgress
from wild_catalog.identify_pipeline.batch_pipeline import IndependentBatchPipeline
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/batches", tags=["batch identification"])
BatchToken = Annotated[str, Header(alias="X-Batch-Token", max_length=128)]
LocalToken = Annotated[str | None, Header(alias="X-Local-Transport-Token", max_length=256)]


class LocalVerificationUnavailableError(WildCatalogError):
    code = "local_verification_unavailable"
    message = "Local verification unavailable; use HTTP upload."
    status_code = 404


class LocalProbe(BatchModel):
    root_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$",
    )
    challenge_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class LocalRepresentation(BatchModel):
    root_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$",
    )
    relative_path: str = Field(min_length=1, max_length=4096, repr=False)
    byte_count: int = Field(gt=0)
    sample_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    embedded_preview: bool = False


class TransportCapabilities(BatchModel):
    http_upload: bool = True
    local_file_transport: bool = False
    automatic_local_transport: bool = False
    local_embedded_previews: bool = False
    lightroom_render_fallback: bool = True
    local_verification_version: int | None = None
    root_ids: tuple[str, ...] = ()


class LocalRendezvous(BatchModel):
    directory_id: str


class LocalTicket(BatchModel):
    ticket_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class LocalProof(BatchModel):
    sha256: str


class BatchCreated(BatchProgress):
    batch_token: str = Field(repr=False)


@lru_cache(maxsize=1)
def get_batch_store() -> BatchStore:
    return BatchStore(BatchLimits(min_free_bytes=10 * 1024**3))


Store = Annotated[BatchStore, Depends(get_batch_store)]
Config = Annotated[Settings, Depends(get_settings)]
Pipeline = Annotated[IdentifyPipeline, Depends(get_identify_pipeline)]


def wire_progress(batch: BatchSession, progress: BatchProgress) -> BatchProgress:
    if not batch.manifest.compact_progress or progress.status == "completed":
        return progress
    # Intermediate callers need requests and a count, not repeated predictions.
    # The full results remain in memory and in durable archive snapshots.
    return progress.model_copy(update={
        "results": (),
        "provisional_frame_ids": (),
        "finalized_frame_count": len(batch.results),
    })


@router.get("/capabilities", response_model=TransportCapabilities)
def transport_capabilities(
    settings: Config, response: Response, request: Request, local_token: LocalToken = None,
) -> TransportCapabilities:
    response.headers["Cache-Control"] = "no-store"
    roots = authorized_roots(settings, local_token)
    return TransportCapabilities(
        local_file_transport=bool(roots),
        automatic_local_transport=available(request.client.host if request.client else None),
        local_embedded_previews=bool(roots),
        local_verification_version=1 if roots else None,
        root_ids=tuple(sorted(roots)),
    )


@router.post("/{batch_id}/local/rendezvous", response_model=LocalRendezvous)
async def local_rendezvous(
    batch_id: str, token: BatchToken, store: Store, request: Request, response: Response,
) -> LocalRendezvous:
    if not available(request.client.host if request.client else None):
        raise LocalVerificationUnavailableError()
    response.headers["Cache-Control"] = "no-store"
    async with store.lease(batch_id, token) as batch:
        try:
            if batch.local_tickets is None:
                batch.local_tickets = LocalTickets()
            return LocalRendezvous(directory_id=batch.local_tickets.name)
        except (LocalFileUnavailableError, OSError):
            raise LocalVerificationUnavailableError() from None


@router.post(
    "/{batch_id}/frames/{frame_id}/representations/{representation_id}/local-ticket",
    response_model=BatchProgress,
)
async def register_local_ticket(
    batch_id: str, frame_id: str, representation_id: str, ticket: LocalTicket,
    token: BatchToken, store: Store, request: Request,
) -> BatchProgress:
    if not available(request.client.host if request.client else None):
        raise LocalVerificationUnavailableError()
    async with store.lease(batch_id, token) as batch:
        try:
            progress = batch.register_ticket(frame_id, representation_id, ticket.ticket_id)
        except (LocalFileUnavailableError, OSError):
            raise LocalVerificationUnavailableError() from None
        return wire_progress(batch, progress)


@router.post("/{batch_id}/local/probe", response_model=LocalProof)
async def probe_local_root(
    batch_id: str, probe: LocalProbe, token: BatchToken, store: Store, settings: Config,
    response: Response, local_token: LocalToken = None,
) -> LocalProof:
    response.headers["Cache-Control"] = "no-store"
    async with store.lease(batch_id, token) as batch:
        # Failed renegotiation revokes any earlier authorization for this root.
        batch.verified_local_roots.pop(probe.root_id, None)
        try:
            root, digest = verify_root(
                settings, local_token, probe.root_id, probe.challenge_id,
            )
        except LocalFileUnavailableError:
            raise LocalVerificationUnavailableError() from None
        batch.verified_local_roots[probe.root_id] = root
        return LocalProof(sha256=digest)


@router.post("", status_code=201, response_model=BatchCreated)
async def create_batch(manifest: BatchManifest, store: Store, settings: Config) -> BatchCreated:
    batch = store.create(manifest, settings.max_upload_bytes)
    return BatchCreated(
        **wire_progress(batch, batch.progress()).model_dump(), batch_token=batch.token,
    )


@router.put(
    "/{batch_id}/frames/{frame_id}/representations/{representation_id}",
    response_model=BatchProgress,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {
                "type": "string", "format": "binary",
            }}},
        },
    },
)
async def upload_representation(
    batch_id: str, frame_id: str, representation_id: str,
    request: Request, token: BatchToken, store: Store,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        progress = await batch.upload(frame_id, representation_id, request.stream())
        return wire_progress(batch, progress)


@router.post(
    "/{batch_id}/frames/{frame_id}/representations/{representation_id}/local",
    response_model=BatchProgress,
)
async def register_local_representation(
    batch_id: str, frame_id: str, representation_id: str, asset: LocalRepresentation,
    token: BatchToken, store: Store, settings: Config, local_token: LocalToken = None,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        if asset.root_id not in authorized_roots(settings, local_token):
            raise LocalVerificationUnavailableError()
        try:
            progress = batch.register_local(
                frame_id, representation_id, asset.root_id, asset.relative_path,
                asset.byte_count, asset.sample_sha256,
                embedded_preview=asset.embedded_preview,
            )
        except LocalFileUnavailableError:
            raise LocalVerificationUnavailableError() from None
        return wire_progress(batch, progress)


@router.post(
    "/{batch_id}/frames/{frame_id}/representations/{representation_id}/unavailable",
    response_model=BatchProgress,
)
async def unavailable_representation(
    batch_id: str, frame_id: str, representation_id: str, token: BatchToken, store: Store,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        progress = batch.mark_unavailable(frame_id, representation_id)
        return wire_progress(batch, progress)


@router.post("/{batch_id}/advance", response_model=BatchProgress)
async def advance_batch(
    batch_id: str, token: BatchToken, store: Store, pipeline: Pipeline, settings: Config,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        provider = RepresentationProvider(settings)
        archive_dir = settings.response_archive_dir / "batches"
        upload_free = batch.check_storage(Path(batch.directory.name))
        archive_free = (
            batch.check_storage(archive_dir) if batch.manifest.archive_evidence else None
        )
        logger.info("Batch %s: finalized=%d upload_free_bytes=%d archive_free_bytes=%s",
                    batch_id, len(batch.results), upload_free, archive_free)
        if batch.manifest.archive_evidence:
            batch.evidence_crop_dir = archive_dir / f"{batch.batch_id}-crops"
        try:
            if batch.manifest.execution_mode == "burst":
                progress = batch.advance_burst(pipeline, provider)
            else:
                progress = batch.advance(IndependentBatchPipeline(
                    pipeline, provider,
                    review_sink=(
                        batch.retain_final_evidence
                        if batch.manifest.include_review_images or batch.manifest.archive_evidence
                        else None
                    ),
                    evidence_sink=(
                        batch.record_evidence if batch.manifest.archive_evidence else None
                    ),
                ))
            if batch.manifest.archive_evidence:
                archive_batch(archive_dir, batch, progress, settings)
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise BatchStorageError() from exc
            raise
        return wire_progress(batch, progress)


@router.get(
    "/{batch_id}/frames/{frame_id}/objects/{object_index}/review-image",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
async def get_review_image(
    batch_id: str, frame_id: str, object_index: int, token: BatchToken, store: Store,
) -> Response:
    async with store.lease(batch_id, token) as batch:
        data, result, obj = batch.review_image(frame_id, object_index)
        return Response(
            content=data, media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-ID": result.frame_id,
                "X-Object-Index": str(object_index),
                "X-Coordinate-Space": result.coordinate_space or "",
                "X-Bounding-Box": json.dumps(obj.bounding_box),
            },
        )


@router.delete("/{batch_id}", status_code=204)
async def delete_batch(batch_id: str, token: BatchToken, store: Store) -> Response:
    async with store.lease(batch_id, token) as batch:
        store.remove(batch)
    return Response(status_code=204)
