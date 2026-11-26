import hashlib
import json
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wild_catalog.api.app import app
from wild_catalog.api.batch_routes import get_batch_store
from wild_catalog.api.batch_sessions import BatchStore
from wild_catalog.api.dependencies import get_settings
from wild_catalog.api.local_files import supported
from wild_catalog.api.local_transport import authorized_roots
from wild_catalog.core.settings import Settings

KEY = "a" * 64


@pytest.fixture
def transport_client(tmp_path: Path):
    store = BatchStore()
    settings = Settings(
        local_roots_json=json.dumps({"photos": str(tmp_path)}),
        local_transport_token=KEY,
    )
    overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_batch_store] = lambda: store
    try:
        yield TestClient(app), store
    finally:
        store.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


def create(client):
    response = client.post("/v1/batches", json={"frames": [{
        "frame_id": "a", "source_id": "a", "representations": [{
            "representation_id": "full", "role": "full", "filename": "photo.jpg",
        }],
    }]})
    assert response.status_code == 201
    data = response.json()
    return data["batch_id"], {"X-Batch-Token": data["batch_token"]}


def test_capabilities_default_upload_only(transport_client):
    client, _ = transport_client
    for headers in ({}, {"X-Local-Transport-Token": "wrong"}):
        response = client.get("/v1/batches/capabilities", headers=headers)
        assert response.status_code == 200
        assert response.json() == {
            "http_upload": True,
            "local_file_transport": False,
            "automatic_local_transport": False,
            "local_embedded_previews": False,
            "lightroom_render_fallback": True,
            "local_verification_version": None,
            "root_ids": [],
        }


@pytest.mark.skipif(not supported(), reason="Safe filesystem opens unavailable")
def test_verification_requires_shared_nonce_and_both_tokens(transport_client, tmp_path):
    client, store = transport_client
    batch_id, headers = create(client)
    second_id, _ = create(client)
    auth = {**headers, "X-Local-Transport-Token": KEY}
    capabilities = client.get("/v1/batches/capabilities", headers=auth).json()
    assert capabilities["local_verification_version"] == 1
    assert capabilities["root_ids"] == ["photos"]
    assert capabilities["local_file_transport"] is True
    assert capabilities["local_embedded_previews"] is True
    challenge_id = secrets.token_hex(16)
    body = {"root_id": "photos", "challenge_id": challenge_id}
    url = f"/v1/batches/{batch_id}/local/probe"
    assert client.post(url, headers=auth, json=body).status_code == 404
    nonce = secrets.token_bytes(32)
    probe = tmp_path / f".wildcatalog-probe-{challenge_id}"
    probe.write_bytes(nonce)
    assert client.post(url, headers=headers, json=body).status_code == 404
    assert client.post(url, headers={
        **auth, "X-Batch-Token": "wrong",
    }, json=body).status_code == 404
    assert client.post(url, headers=auth, json={
        **body, "root_id": "unapproved",
    }).status_code == 404
    verified = client.post(url, headers=auth, json=body)
    assert verified.status_code == 200
    assert verified.headers["Cache-Control"] == "no-store"
    assert verified.json() == {"sha256": hashlib.sha256(nonce).hexdigest()}
    assert "photos" in store._sessions[batch_id].verified_local_roots
    assert not store._sessions[second_id].verified_local_roots
    probe.unlink()
    assert client.post(url, headers=auth, json=body).status_code == 404
    assert not store._sessions[batch_id].verified_local_roots
    assert client.delete(f"/v1/batches/{batch_id}", headers=headers).status_code == 204
    assert client.post(url, headers=auth, json=body).status_code == 404


@pytest.mark.parametrize("config", [
    "{", "[]", '{"photos":"relative"}', '{"../photos":"/photos"}',
    '{"photos":123}',
])
def test_invalid_root_config_fails_closed(config):
    assert authorized_roots(Settings(
        local_roots_json=config, local_transport_token=KEY,
    ), KEY) == {}


def test_unconfigured_key_fails_closed():
    assert authorized_roots(Settings(local_roots_json='{"photos":"/photos"}'), "") == {}


@pytest.mark.skipif(not supported(), reason="Safe filesystem opens unavailable")
def test_automatic_local_ticket_requires_private_file_and_batch(transport_client, tmp_path):
    remote, store = transport_client
    client = TestClient(app, client=("127.0.0.1", 50123))
    batch_id, headers = create(client)
    second_id, second_headers = create(client)
    rendezvous = f"/v1/batches/{batch_id}/local/rendezvous"
    assert remote.post(rendezvous, headers=headers).status_code == 404
    assert client.get("/v1/batches/capabilities").json()["automatic_local_transport"]
    assert client.post(rendezvous, headers={"X-Batch-Token": "wrong"}).status_code == 404
    response = client.post(rendezvous, headers=headers)
    assert response.status_code == 200
    directory = Path("/tmp") / response.json()["directory_id"]
    assert directory.stat().st_mode & 0o077 == 0
    assert client.post(rendezvous, headers=headers).json() == response.json()
    second_url = f"/v1/batches/{second_id}/local/rendezvous"
    assert client.post(second_url, headers=second_headers).json() != response.json()
    path = tmp_path / "photo.jpg"
    data = b"sample bytes"
    path.write_bytes(data)
    url = f"/v1/batches/{batch_id}/frames/a/representations/full/local-ticket"
    ticket = secrets.token_hex(16)
    body = {"ticket_id": ticket}
    assert client.post(url, headers=headers, json=body).status_code == 404
    ticket_path = directory / f"{ticket}.ticket"
    metadata = {
        "frame_id": "a", "representation_id": "full", "path": str(path),
        "byte_count": len(data), "embedded_preview": False,
    }
    ticket_path.write_bytes(json.dumps(metadata).encode() + b"\n" + data)
    assert remote.post(url, headers=headers, json=body).status_code == 404
    other = f"/v1/batches/{second_id}/frames/a/representations/full/local-ticket"
    assert client.post(other, headers=second_headers, json=body).status_code == 404
    assert client.post(url, headers=headers, json=body).status_code == 200
    assert not ticket_path.exists()
    assert store._sessions[batch_id].local_assets[("a", "full")].size == len(data)
    assert client.post(url, headers=headers, json=body).status_code == 404
    assert client.delete(f"/v1/batches/{batch_id}", headers=headers).status_code == 204
    assert not directory.exists()
    assert path.read_bytes() == data


@pytest.mark.skipif(not supported(), reason="Safe filesystem opens unavailable")
@pytest.mark.parametrize("failure", ["sample", "frame", "traversal", "symlink", "filename"])
def test_automatic_ticket_rejects_invalid_file_proof(transport_client, tmp_path, failure):
    _, store = transport_client
    client = TestClient(app, client=("127.0.0.1", 50123))
    batch_id, headers = create(client)
    response = client.post(f"/v1/batches/{batch_id}/local/rendezvous", headers=headers)
    directory = Path("/tmp") / response.json()["directory_id"]
    data = b"sample"
    path = tmp_path / "photo.jpg"
    path.write_bytes(data)
    metadata = {
        "frame_id": "a", "representation_id": "full", "path": str(path),
        "byte_count": len(data), "embedded_preview": False,
    }
    if failure == "sample":
        data = b"wrong!"
    elif failure == "frame":
        metadata["frame_id"] = "other"
    elif failure == "traversal":
        metadata["path"] = str(tmp_path / ".." / tmp_path.name / path.name)
    elif failure == "symlink":
        path.unlink()
        target = tmp_path / "target.jpg"
        target.write_bytes(data)
        path.symlink_to(target)
    elif failure == "filename":
        metadata["path"] = str(tmp_path / "other.jpg")
        Path(metadata["path"]).write_bytes(data)
    ticket = secrets.token_hex(16)
    (directory / f"{ticket}.ticket").write_bytes(json.dumps(metadata).encode() + b"\n" + data)
    url = f"/v1/batches/{batch_id}/frames/a/representations/full/local-ticket"
    assert client.post(url, headers=headers, json={"ticket_id": ticket}).status_code == 404
    assert not store._sessions[batch_id].local_assets


def test_force_http_for_benchmark(monkeypatch):
    from wild_catalog.api.local_tickets import available

    monkeypatch.setenv("WILD_CATALOG_FORCE_HTTP", "1")
    assert not available("127.0.0.1")
    assert not available("::1")
