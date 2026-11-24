import asyncio
from pathlib import Path

import pytest

from wild_catalog.api.batch_sessions import (
    BatchCapacityError,
    BatchConflictError,
    BatchLimits,
    BatchNotFoundError,
    BatchStore,
)
from wild_catalog.core.errors import PayloadTooLargeError
from wild_catalog.identify_pipeline.batch_models import BatchManifest


def manifest():
    return BatchManifest.model_validate({
        "frames": [{
            "frame_id": "a", "source_id": "a",
            "representations": [{
                "representation_id": "full", "role": "full", "filename": "a.ARW",
            }],
        }],
    })


async def chunks(*values):
    for value in values:
        yield value


def test_actual_byte_limit_and_partial_cleanup():
    async def run():
        store = BatchStore()
        try:
            session = store.create(manifest(), max_upload_bytes=3)
            with pytest.raises(PayloadTooLargeError):
                async with store.lease(session.batch_id, session.token):
                    await session.upload("a", "full", chunks(b"ab", b"cd"))
            assert session.received_bytes == 0
            assert not list(Path(session.directory.name).iterdir())
            assert len(session.progress().requested) == 1
        finally:
            store.close()

    asyncio.run(run())


def test_capacity_expiry_and_cleanup():
    now = [0.0]
    store = BatchStore(BatchLimits(max_sessions=1, idle_seconds=2), clock=lambda: now[0])
    first = store.create(manifest(), 100)
    path = Path(first.directory.name)
    try:
        with pytest.raises(BatchCapacityError):
            store.create(manifest(), 100)
        now[0] = 3.0
        second = store.create(manifest(), 100)
        assert first.batch_id != second.batch_id
        assert not path.exists()

        async def run():
            with pytest.raises(BatchNotFoundError):
                async with store.lease(first.batch_id, first.token):
                    pytest.fail("Expired session was accessible")

        asyncio.run(run())
    finally:
        store.close()


def test_concurrent_lease_is_rejected_and_expiry_does_not_remove_busy_session():
    async def run():
        now = [0.0]
        store = BatchStore(BatchLimits(idle_seconds=2), clock=lambda: now[0])
        session = store.create(manifest(), 100)
        try:
            async with store.lease(session.batch_id, session.token):
                now[0] = 10.0
                store.expire()
                assert Path(session.directory.name).exists()
                with pytest.raises(BatchConflictError):
                    async with store.lease(session.batch_id, session.token):
                        pytest.fail("Concurrent operation was accepted")
            now[0] = 13.0
            store.expire()
            assert not Path(session.directory.name).exists()
        finally:
            store.close()

    asyncio.run(run())
