"""Remote manifest/upload API; independent mode is the reference implementation."""

import json
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import Field

from wild_catalog.api.batch_sessions import BatchStore
from wild_catalog.api.dependencies import get_identify_pipeline, get_settings
from wild_catalog.conversion.representations import RepresentationProvider
from wild_catalog.core.settings import Settings
from wild_catalog.identify_pipeline.batch_models import BatchManifest, BatchProgress
from wild_catalog.identify_pipeline.batch_pipeline import IndependentBatchPipeline
from wild_catalog.identify_pipeline.identify_pipeline import IdentifyPipeline

router = APIRouter(prefix="/v1/batches", tags=["batch identification"])
BatchToken = Annotated[str, Header(alias="X-Batch-Token", max_length=128)]


class BatchCreated(BatchProgress):
    batch_token: str = Field(repr=False)


@lru_cache(maxsize=1)
def get_batch_store() -> BatchStore:
    return BatchStore()


Store = Annotated[BatchStore, Depends(get_batch_store)]
Config = Annotated[Settings, Depends(get_settings)]
Pipeline = Annotated[IdentifyPipeline, Depends(get_identify_pipeline)]


@router.post("", status_code=201, response_model=BatchCreated)
async def create_batch(manifest: BatchManifest, store: Store, settings: Config) -> BatchCreated:
    batch = store.create(manifest, settings.max_upload_bytes)
    return BatchCreated(**batch.progress().model_dump(), batch_token=batch.token)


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
        return await batch.upload(frame_id, representation_id, request.stream())


@router.post(
    "/{batch_id}/frames/{frame_id}/representations/{representation_id}/unavailable",
    response_model=BatchProgress,
)
async def unavailable_representation(
    batch_id: str, frame_id: str, representation_id: str, token: BatchToken, store: Store,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        return batch.mark_unavailable(frame_id, representation_id)


@router.post("/{batch_id}/advance", response_model=BatchProgress)
async def advance_batch(
    batch_id: str, token: BatchToken, store: Store, pipeline: Pipeline, settings: Config,
) -> BatchProgress:
    async with store.lease(batch_id, token) as batch:
        provider = RepresentationProvider(settings)
        if batch.manifest.execution_mode == "burst":
            return batch.advance_burst(pipeline, provider)
        return batch.advance(IndependentBatchPipeline(
            pipeline, provider,
            review_sink=(
                batch.retain_review_images if batch.manifest.include_review_images else None
            ),
        ))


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
