import hashlib
import json
import secrets
import struct
from collections import namedtuple
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from wild_catalog.api.app import app
from wild_catalog.api.batch_routes import get_batch_store
from wild_catalog.api.batch_sessions import BatchLimits, BatchStore
from wild_catalog.api.dependencies import get_identify_pipeline, get_settings
from wild_catalog.api.local_files import (
    LocalFileRoot,
    LocalFileUnavailableError,
    sampled_sha256,
    supported,
)
from wild_catalog.core.settings import Settings
from wild_catalog.core.types import BoundingBox, Detection, GpsCoordinates
from wild_catalog.identify_pipeline.identified_object import IdentifiedObject
from wild_catalog.identify_pipeline.prediction import CanonicalTaxon, Prediction


def jpeg():
    output = BytesIO()
    Image.new("RGB", (30, 20)).save(output, format="JPEG")
    return output.getvalue()


def frame(frame_id, data=None):
    spec = {"representation_id": "original", "role": "full", "filename": "bird.jpg"}
    if data is not None:
        spec.update(byte_count=len(data), sha256=hashlib.sha256(data).hexdigest())
    return {
        "frame_id": frame_id,
        "source_id": frame_id,
        "representations": [
            {"representation_id": "preview", "role": "preview", "filename": "preview.jpg"},
            spec,
        ],
    }


class FakePipeline:
    def __init__(self):
        self.calls = []

    def identify_pixels(self, image, gps, *, common_name_language):
        self.calls.append((image.size, gps, common_name_language))
        box = BoundingBox(0, 0, 10, 10)
        return (IdentifiedObject(
            box, box,
            (Prediction(
                confidence=0.9, canonical_taxon=CanonicalTaxon("inaturalist", 42),
                taxonomy=("Animalia", "Corvus", "Corvus corax"),
                taxonomy_rank_names=("kingdom", "genus", "species"),
                taxonomy_common_names=("Animals", "Ravens", "Common Raven"),
                is_present=True,
            ),),
        ),)


@pytest.fixture
def batch_client():
    store = BatchStore(BatchLimits(window=2))
    pipeline = FakePipeline()
    overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_batch_store] = lambda: store
    app.dependency_overrides[get_identify_pipeline] = lambda: pipeline
    try:
        yield TestClient(app), pipeline, store
    finally:
        store.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


def create(client, frames, **kwargs):
    response = client.post("/v1/batches", json={"frames": frames, **kwargs})
    assert response.status_code == 201, response.text
    payload = response.json()
    return (
        "/v1/batches/" + payload["batch_id"],
        {"X-Batch-Token": payload["batch_token"]},
        payload,
    )


def put(client, base, headers, frame_id, data, representation="original"):
    return client.put(
        f"{base}/frames/{frame_id}/representations/{representation}",
        headers=headers, content=data,
    )


def advance(client, base, headers):
    response = client.post(base + "/advance", headers=headers, content=b"")
    assert response.status_code == 200, response.text
    return response.json()


def test_remote_window_order_and_idempotent_advance(batch_client):
    client, pipeline, _ = batch_client
    data = jpeg()
    frames = [frame("a", data), frame("b", data), frame("c", data)]
    frames[0]["gps"] = {"latitude": 12, "longitude": 34}
    frames[0]["common_name_language"] = "fr-FR"
    base, headers, initial = create(client, frames)
    assert [r["frame_id"] for r in initial["requested"]] == ["a", "b"]
    assert put(client, base, headers, "c", data).status_code == 409
    assert put(client, base, headers, "a", data, "preview").status_code == 409
    assert put(client, base, headers, "b", data).status_code == 200
    assert advance(client, base, headers)["results"] == []
    assert not pipeline.calls
    assert put(client, base, headers, "a", data).status_code == 200
    first = advance(client, base, headers)
    assert [r["frame_id"] for r in first["results"]] == ["a", "b"]
    assert [r["frame_id"] for r in first["requested"]] == ["c"]
    assert pipeline.calls[0] == ((30, 20), GpsCoordinates(12, 34), "fr-FR")
    assert first["results"][0]["coordinate_space"] == "original:full_quality"
    prediction = first["results"][0]["objects"][0]["predictions"][0]
    assert prediction["canonical_taxon_id"] == 42
    assert prediction["taxonomy_rank_names"] == ["kingdom", "genus", "species"]
    assert prediction["common_names"] == ["Animals", "Ravens", "Common Raven"]
    assert prediction["is_present"] is True
    assert advance(client, base, headers) == first
    assert put(client, base, headers, "a", data).status_code == 200
    assert len(pipeline.calls) == 2
    assert put(client, base, headers, "c", data).status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert [r["frame_id"] for r in final["results"]] == ["a", "b", "c"]
    assert advance(client, base, headers) == final
    assert len(pipeline.calls) == 3


def test_compact_progress_keeps_final_results(batch_client):
    client, _, _ = batch_client
    data = jpeg()
    base, headers, initial = create(
        client, [frame("a", data), frame("b", data), frame("c", data)],
        compact_progress=True,
    )
    assert initial["finalized_frame_count"] == 0
    assert put(client, base, headers, "a", data).status_code == 200
    assert put(client, base, headers, "b", data).status_code == 200
    first = advance(client, base, headers)
    assert first["results"] == []
    assert first["finalized_frame_count"] == 2
    assert put(client, base, headers, "c", data).json()["finalized_frame_count"] == 2
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert [r["frame_id"] for r in final["results"]] == ["a", "b", "c"]


def test_storage_reserve_stops_upload_and_advance(
    batch_client, monkeypatch,
):
    client, pipeline, store = batch_client
    data = jpeg()
    base, headers, _ = create(client, [frame("a", data)])
    session = next(iter(store._sessions.values()))
    session.limits = BatchLimits(window=2, min_free_bytes=1000)
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(
        "wild_catalog.api.batch_sessions.shutil.disk_usage", lambda _: usage(2000, 1500, 500),
    )
    response = put(client, base, headers, "a", data)
    assert response.status_code == 507
    assert not session.assets
    assert not list(Path(session.directory.name).iterdir())
    assert client.post(base + "/advance", headers=headers).status_code == 507
    assert not pipeline.calls
    monkeypatch.setattr(
        "wild_catalog.api.batch_sessions.shutil.disk_usage",
        lambda _: usage(10000, 0, 10000),
    )
    assert put(client, base, headers, "a", data).status_code == 200
    assert advance(client, base, headers)["status"] == "completed"


def test_digest_validation_and_conflicting_retry(batch_client):
    client, _, _ = batch_client
    data = jpeg()
    base, headers, _ = create(client, [frame("a", data), frame("b")])
    assert put(client, base, headers, "a", b"bad").status_code == 400
    assert put(client, base, headers, "a", data).status_code == 200
    assert put(client, base, headers, "b", data).status_code == 200
    assert put(client, base, headers, "b", b"bad").status_code == 409


def test_partial_failure_and_unavailable_are_not_no_detection(batch_client):
    client, pipeline, _ = batch_client
    base, headers, _ = create(client, [frame("a"), frame("b")])
    assert put(client, base, headers, "a", b"invalid").status_code == 200
    missing_url = base + "/frames/b/representations/original/unavailable"
    assert client.post(missing_url, headers=headers, content=b"").status_code == 200
    results = advance(client, base, headers)["results"]
    assert [r["status"] for r in results] == ["failed", "failed"]
    assert results[1]["error_code"] == "representation_unavailable"
    assert not pipeline.calls
    assert client.post(missing_url, headers=headers, content=b"").status_code == 200


def test_batch_token_required_and_delete_removes_session(batch_client):
    client, _, store = batch_client
    base, headers, _ = create(client, [frame("a")])
    session = next(iter(store._sessions.values()))
    assert client.post(base + "/advance", content=b"").status_code == 400
    wrong = {"X-Batch-Token": "not-the-token"}
    assert client.post(base + "/advance", headers=wrong, content=b"").status_code == 404
    assert client.delete(base, headers=headers).status_code == 204
    assert not store._sessions
    assert not Path(session.directory.name).exists()
    assert client.post(base + "/advance", headers=headers, content=b"").status_code == 404


@pytest.mark.parametrize("payload", [
    {"frames": [frame("a"), frame("a")]},
    {"frames": [frame("a")], "execution_mode": "invalid"},
    {"frames": [{**frame("a"), "path": "/tmp/private.jpg"}]},
    {"frames": [{**frame("a"), "captured_at": 123}]},
])
def test_invalid_manifest(batch_client, payload):
    client, _, _ = batch_client
    assert client.post("/v1/batches", json=payload).status_code == 400


def burst_jpeg(*, empty=False):
    output = BytesIO()
    with Image.new("RGB", (800, 800), "gray" if not empty else "black") as image:
        if not empty:
            draw = ImageDraw.Draw(image)
            draw.rectangle((100, 100, 239, 239), fill="black")
            draw.rectangle((100, 100, 169, 239), fill="white")
        image.save(output, format="JPEG")
    return output.getvalue()


def burst_frame(index, **overrides):
    result = frame(f"f{index}")
    result.update(
        camera_id="camera",
        session_id="session",
        captured_at=f"2026-11-24T12:00:00.{index:03d}Z",
        fractional_digits=3,
        gps_absent=True,
    )
    result.update(overrides)
    return result


class FakeBurstPipeline:
    def __init__(self):
        self.detector_inputs = 0
        self.classifier_inputs = 0

    def detect_pixels(self, image):
        self.detector_inputs += 1
        if image.getpixel((0, 0))[0] < 10:
            return []
        return [Detection(BoundingBox(100, 100, 240, 240), 0.95, 0)]

    def classify_detection(self, image, detection, gps, *, common_name_language):
        self.classifier_inputs += 1
        return IdentifiedObject(
            detection.box, detection.box,
            (
                Prediction(
                    confidence=0.95, canonical_taxon=CanonicalTaxon("inaturalist", 42),
                    taxonomy=("Animalia", "Corvus", "Corvus corax"),
                    taxonomy_rank_names=("kingdom", "genus", "species"),
                    taxonomy_common_names=("Animals", "Ravens", "Common Raven"),
                    is_present=True,
                ),
                Prediction(confidence=0.05, canonical_taxon=CanonicalTaxon("inaturalist", 43)),
            ),
        )


@pytest.fixture
def burst_client():
    store = BatchStore(BatchLimits(burst_window=4))
    pipeline = FakeBurstPipeline()
    overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_batch_store] = lambda: store
    app.dependency_overrides[get_identify_pipeline] = lambda: pipeline
    try:
        yield TestClient(app), pipeline, store
    finally:
        store.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


def test_archive_keeps_rejected_and_retained_evidence_after_session_delete(
    burst_client, tmp_path, monkeypatch,
):
    client, pipeline, _ = burst_client
    monkeypatch.setitem(
        app.dependency_overrides, get_settings,
        lambda: Settings(response_archive_dir=tmp_path),
    )
    monkeypatch.setattr(pipeline, "detect_pixels", lambda image: [
        Detection(BoundingBox(100, 100, 240, 240), 0.95, 0),
        Detection(BoundingBox(300, 300, 440, 440), 0.4, 0),
    ])
    monkeypatch.setattr(
        "wild_catalog.burst.pipeline.crop_detail",
        lambda image, box: 0.08 if box.xmin == 100 else 0.02,
    )
    base, headers, initial = create(
        client, [burst_frame(0), burst_frame(1)], execution_mode="burst",
        archive_evidence=True, archive_run_id="run-test",
        burst_min_detection_confidence=0.6, burst_min_crop_detail=0.05,
    )
    data = burst_jpeg()
    for index in range(2):
        assert put(client, base, headers, f"f{index}", data, "preview").status_code == 200
    progress = advance(client, base, headers)
    while progress["status"] != "completed":
        for request in progress["requested"]:
            assert put(
                client, base, headers, request["frame_id"], data, request["representation_id"],
            ).status_code == 200
        progress = advance(client, base, headers)
    path = tmp_path / "batches" / f"{initial['batch_id']}.json"
    archive = json.loads(path.read_text())
    assert archive["manifest"]["archive_run_id"] == "run-test"
    assert archive["progress"] == progress
    assert len(archive["detector_attempts"]) == 4
    assert len(archive["classifier_attempts"]) == 2
    assert len(archive["asset_receipts"]) == 4
    for attempt in archive["detector_attempts"]:
        assert (path.parent / archive["crop_directory"] / attempt["frame_image"]).is_file()
        retained, rejected = attempt["detections"]
        assert retained["disposition"] == "retained"
        assert rejected["disposition"] == "confidence"
        assert rejected["confidence_failed"] is True
        assert rejected["detail_failed"] is True
        assert rejected["crop_detail"] == 0.02
        for candidate in (retained, rejected):
            assert (path.parent / archive["crop_directory"] / candidate["crop_file"]).is_file()
    assert advance(client, base, headers) == progress
    assert client.delete(base, headers=headers).status_code == 204
    assert path.exists()
    assert len(json.loads(path.read_text())["detector_attempts"]) == 4


def test_analysis_archives_final_crops_and_groups_without_review_cache(
    burst_client, tmp_path, monkeypatch,
):
    client, _, store = burst_client
    monkeypatch.setitem(
        app.dependency_overrides, get_settings,
        lambda: Settings(response_archive_dir=tmp_path),
    )
    base, headers, initial = create(
        client, [burst_frame(0), burst_frame(1)], execution_mode="burst",
        archive_evidence=True, include_review_groups=True,
        include_review_images=False,
    )
    for index in range(2):
        assert put(client, base, headers, f"f{index}", burst_jpeg(), "preview").status_code == 200
    progress = advance(client, base, headers)
    assert progress["status"] == "completed"
    objects = [result["objects"][0] for result in progress["results"]]
    assert objects[0]["review_group_id"]
    assert objects[0]["review_group_id"] == objects[1]["review_group_id"]
    session = next(iter(store._sessions.values()))
    assert not session.review_images
    path = tmp_path / "batches" / f"{initial['batch_id']}.json"
    archive = json.loads(path.read_text())
    assert set(archive["final_evidence"]) == {"f0", "f1"}
    for evidence in archive["final_evidence"].values():
        assert evidence["objects"][0]["object_index"] == 1
        assert (path.parent / archive["crop_directory"] / evidence["frame_image"]).is_file()
        crop_directory = path.parent / archive["crop_directory"]
        assert (crop_directory / evidence["objects"][0]["crop_file"]).is_file()
    assert client.delete(base, headers=headers).status_code == 204
    assert path.exists()


def test_burst_remote_preview_only_multiple_windows(burst_client):
    client, pipeline, store = burst_client
    data = burst_jpeg()
    frames = [burst_frame(i) for i in range(8)]
    base, headers, initial = create(client, frames, execution_mode="burst")
    assert [r["role"] for r in initial["requested"]] == ["preview"] * 4
    assert put(client, base, headers, "f0", data).status_code == 409
    assert put(client, base, headers, "f4", data, "preview").status_code == 409

    for i in range(4):
        assert put(client, base, headers, f"f{i}", data, "preview").status_code == 200
    first = advance(client, base, headers)
    assert [r["frame_id"] for r in first["results"]] == [f"f{i}" for i in range(4)]
    assert first["provisional_frame_ids"] == []
    assert first["operation_counts"]["classifier_inputs"] == 1
    assert first["operation_counts"]["reused_classifier_inputs"] == 3
    assert first["operation_counts"]["full_decode_attempts"] == 0
    assert [r["frame_id"] for r in first["requested"]] == [f"f{i}" for i in range(4, 8)]
    assert not list(Path(next(iter(store._sessions.values())).directory.name).iterdir())
    assert advance(client, base, headers) == first
    assert put(client, base, headers, "f0", data, "preview").status_code == 200
    assert put(client, base, headers, "f0", b"different", "preview").status_code == 409

    for i in range(4, 8):
        assert put(client, base, headers, f"f{i}", data, "preview").status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["provisional_frame_ids"] == []
    assert final["operation_counts"]["received_bytes"] == len(data) * 8
    assert final["operation_counts"]["classifier_inputs"] == 2
    assert final["operation_counts"]["reused_classifier_inputs"] == 6
    assert final["operation_counts"]["detector_inputs"] == 8
    assert pipeline.detector_inputs == 8
    assert pipeline.classifier_inputs == 2
    objects = [item["objects"][0] for item in final["results"]]
    assert objects[0]["track_id"] != objects[4]["track_id"]
    assert objects[3]["evidence_frame_ids"] == ["f0"]
    assert objects[3]["predictions"] == objects[0]["predictions"]
    assert objects[3]["predictions"][0]["taxonomy_rank_names"] == ["kingdom", "genus", "species"]
    assert objects[3]["predictions"][0]["is_present"] is True
    assert objects[7]["evidence_frame_ids"] == ["f4"]
    assert advance(client, base, headers) == final


def test_burst_remote_escalation_is_resumable(burst_client):
    client, pipeline, _ = burst_client
    data = burst_jpeg()
    # All previews describe the same scene except the middle empty frame;
    # use a low-confidence detection instead of a scene cut for escalation.
    original = pipeline.detect_pixels

    def detect(image):
        detections = original(image)
        if pipeline.detector_inputs == 2:
            return [Detection(detections[0].box, 0.4, 0)]
        return detections

    pipeline.detect_pixels = detect
    base, headers, _ = create(
        client, [burst_frame(i) for i in range(3)], execution_mode="burst",
    )
    for i in range(3):
        assert put(client, base, headers, f"f{i}", data, "preview").status_code == 200
    pending = advance(client, base, headers)
    assert pending["provisional_frame_ids"] == ["f0"]
    assert [(r["frame_id"], r["role"]) for r in pending["requested"]] == [("f1", "full")]
    assert pending["operation_counts"]["detector_inputs"] == 2
    assert advance(client, base, headers) == pending
    assert put(client, base, headers, "f1", data).status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["provisional_frame_ids"] == []
    assert final["results"][1]["fallback_reason"] == "low_detection_confidence"
    assert final["results"][1]["coordinate_space"] == "original:full_quality"
    assert final["operation_counts"]["full_decode_attempts"] == 1
    assert final["operation_counts"]["detector_inputs"] == 4
    assert final["operation_counts"]["classifier_inputs"] == 3


def test_burst_missing_preview_requires_full_and_unavailable_is_failed(burst_client):
    client, _, _ = burst_client
    base, headers, _ = create(client, [burst_frame(0)], execution_mode="burst")
    missing = base + "/frames/f0/representations/preview/unavailable"
    assert client.post(missing, headers=headers, content=b"").status_code == 200
    pending = advance(client, base, headers)
    assert pending["requested"][0]["role"] == "full"
    missing_full = base + "/frames/f0/representations/original/unavailable"
    assert client.post(missing_full, headers=headers, content=b"").status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["results"][0]["status"] == "failed"
    assert final["results"][0]["error_code"] == "representation_unavailable"


def test_burst_unknown_gps_initial_advance_requests_full(burst_client):
    client, _, _ = burst_client
    base, headers, initial = create(
        client, [burst_frame(0, gps_absent=False)], execution_mode="burst",
    )
    assert initial["requested"] == []
    pending = advance(client, base, headers)
    assert pending["requested"][0]["role"] == "full"
    assert put(client, base, headers, "f0", burst_jpeg()).status_code == 200
    final = advance(client, base, headers)
    assert final["results"][0]["fallback_reason"] == "gps_context_unknown"
    assert final["operation_counts"]["preview_decode_attempts"] == 0


def test_burst_token_and_delete_cleanup(burst_client):
    client, _, store = burst_client
    base, headers, _ = create(client, [burst_frame(0)], execution_mode="burst")
    wrong = {"X-Batch-Token": "wrong"}
    assert put(client, base, wrong, "f0", burst_jpeg(), "preview").status_code == 404
    assert put(client, base, headers, "f0", burst_jpeg(), "preview").status_code == 200
    directory = Path(next(iter(store._sessions.values())).directory.name)
    assert list(directory.iterdir())
    assert client.delete(base, headers=headers).status_code == 204
    assert not directory.exists()


def test_opt_in_review_image_uses_finalized_pixels(batch_client):
    client, pipeline, store = batch_client
    output = BytesIO()
    with Image.new("RGB", (30, 20), "blue") as image:
        ImageDraw.Draw(image).rectangle((0, 0, 9, 9), fill="red")
        image.save(output, format="JPEG", quality=100, subsampling=0)
    data = output.getvalue()
    base, headers, _ = create(client, [frame("a", data)], include_review_images=True)
    url = base + "/frames/a/objects/1/review-image"
    assert client.get(url, headers=headers).status_code == 409
    assert put(client, base, headers, "a", data).status_code == 200
    assert advance(client, base, headers)["status"] == "completed"
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-id"] == "a"
    assert response.headers["x-object-index"] == "1"
    assert response.headers["x-coordinate-space"] == "original:full_quality"
    assert response.headers["x-bounding-box"] == "[0, 0, 10, 10]"
    with Image.open(BytesIO(response.content)) as crop:
        assert crop.size == (10, 10)
        red, green, blue = crop.getpixel((5, 5))
        assert red > 220 and green < 30 and blue < 30
        assert not crop.getexif()
    assert len(pipeline.calls) == 1
    assert client.get(url, headers={"X-Batch-Token": "wrong"}).status_code == 404
    assert client.get(base + "/frames/a/objects/2/review-image", headers=headers).status_code == 404
    session = next(iter(store._sessions.values()))
    assert session.review_bytes == len(response.content)
    assert client.delete(base, headers=headers).status_code == 204
    assert not session.review_images
    assert session.review_bytes == 0
    assert client.get(url, headers=headers).status_code == 404


def test_review_images_default_off_and_bounded(batch_client):
    client, _, store = batch_client
    data = jpeg()
    base, headers, _ = create(client, [frame("a", data)])
    assert put(client, base, headers, "a", data).status_code == 200
    advance(client, base, headers)
    assert client.get(base + "/frames/a/objects/1/review-image", headers=headers).status_code == 404
    assert not next(iter(store._sessions.values())).review_images
    assert client.delete(base, headers=headers).status_code == 204

    store.limits = BatchLimits(window=2, max_review_bytes=1)
    base, headers, _ = create(client, [frame("a", data)], include_review_images=True)
    assert put(client, base, headers, "a", data).status_code == 200
    result = advance(client, base, headers)["results"][0]
    assert result["status"] == "identified"
    assert client.get(base + "/frames/a/objects/1/review-image", headers=headers).status_code == 404
    assert not next(iter(store._sessions.values())).review_images


def test_burst_review_crops_survive_window_cleanup_without_reanalysis(burst_client):
    client, pipeline, store = burst_client
    data = burst_jpeg()
    base, headers, _ = create(
        client, [burst_frame(i) for i in range(4)],
        execution_mode="burst", include_review_images=True,
    )
    for index in range(4):
        assert put(client, base, headers, f"f{index}", data, "preview").status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["operation_counts"]["reused_classifier_inputs"] == 3
    session = next(iter(store._sessions.values()))
    assert not list(Path(session.directory.name).iterdir())
    for index in range(4):
        response = client.get(base + f"/frames/f{index}/objects/1/review-image", headers=headers)
        assert response.status_code == 200
        assert response.headers["x-bounding-box"] == "[100, 100, 240, 240]"
        with Image.open(BytesIO(response.content)) as crop:
            assert crop.size == (140, 140)
    assert pipeline.detector_inputs == 4
    assert pipeline.classifier_inputs == 1


def test_batch_uses_manifest_metadata_without_reading_source_exif(batch_client, monkeypatch):
    client, pipeline, _ = batch_client

    def reject_metadata(_):
        pytest.fail("Batch must not extract source metadata")

    monkeypatch.setattr(
        "wild_catalog.conversion.service.extract_metadata_from_bytes", reject_metadata,
    )
    data = jpeg()
    frames = [frame("a"), frame("b")]
    frames[0]["gps"] = {"latitude": 12, "longitude": 34}
    base, headers, _ = create(client, frames)
    for item in frames:
        assert put(client, base, headers, item["frame_id"], data).status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert [item["status"] for item in final["results"]] == ["identified", "identified"]
    assert pipeline.calls[0][1] == GpsCoordinates(12, 34)
    assert pipeline.calls[1][1] is None


LOCAL_KEY = "a" * 64
requires_local = pytest.mark.skipif(not supported(), reason="Safe filesystem opens unavailable")


def enable_local(client, base, headers, tmp_path, monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides, get_settings,
        lambda: Settings(
            local_roots_json=json.dumps({"photos": str(tmp_path)}),
            local_transport_token=LOCAL_KEY,
            response_archive_dir=tmp_path / "archive",
        ),
    )
    auth = {**headers, "X-Local-Transport-Token": LOCAL_KEY}
    challenge = secrets.token_hex(16)
    nonce = secrets.token_bytes(32)
    probe = tmp_path / f".wildcatalog-probe-{challenge}"
    probe.write_bytes(nonce)
    try:
        response = client.post(base + "/local/probe", headers=auth, json={
            "root_id": "photos", "challenge_id": challenge,
        })
        assert response.status_code == 200
        assert response.json()["sha256"] == hashlib.sha256(nonce).hexdigest()
    finally:
        probe.unlink()
    return auth


def local_put(client, base, headers, frame_id, data, path, representation="original", **overrides):
    body = {
        "root_id": "photos", "relative_path": path,
        "byte_count": len(data), "sample_sha256": sampled_sha256(data),
    }
    body.update(overrides)
    return client.post(
        f"{base}/frames/{frame_id}/representations/{representation}/local",
        headers=headers, json=body,
    )


@requires_local
def test_local_and_upload_equivalence_and_source_preservation(batch_client, tmp_path, monkeypatch):
    client, pipeline, store = batch_client
    data = jpeg()
    original = tmp_path / "photo.jpg"
    original.write_bytes(data)
    base, headers, _ = create(client, [frame("a", data), frame("b", data)])
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    assert local_put(client, base, headers, "a", data, original.name).status_code == 404
    assert local_put(client, base, auth, "a", data, "../photo.jpg").status_code == 404
    assert local_put(client, base, auth, "a", data, original.name,
                     sample_sha256="0" * 64).status_code == 404
    assert local_put(client, base, auth, "a", data, original.name,
                     byte_count=len(data) + 1).status_code == 404
    assert local_put(client, base, auth, "a", data, original.name).status_code == 200
    assert local_put(client, base, auth, "a", data, original.name).status_code == 200
    session = next(iter(store._sessions.values()))
    assert not list(Path(session.directory.name).iterdir())
    assert put(client, base, headers, "b", data).status_code == 200
    results = advance(client, base, headers)["results"]
    assert results[0]["status"] == "identified"
    assert {**results[0], "frame_id": "b"} == results[1]
    assert len(pipeline.calls) == 2
    assert session.received_bytes == len(data)
    assert session.local_bytes == len(data)
    assert not session.local_assets
    assert not list(Path(session.directory.name).iterdir())
    assert client.delete(base, headers=headers).status_code == 204
    assert original.read_bytes() == data


@requires_local
def test_local_file_disappears_then_upload_succeeds(batch_client, tmp_path, monkeypatch):
    client, pipeline, store = batch_client
    data = jpeg()
    original = tmp_path / "photo.jpg"
    original.write_bytes(data)
    base, headers, _ = create(client, [frame("a", data)])
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    assert local_put(client, base, auth, "a", data, original.name).status_code == 200
    original.unlink()
    pending = advance(client, base, headers)
    assert pending["status"] == "need_input"
    assert pending["requested"] == [
        {"frame_id": "a", "representation_id": "original", "role": "full"},
    ]
    assert not pipeline.calls
    assert advance(client, base, headers) == pending
    original.write_bytes(data)
    assert local_put(client, base, auth, "a", data, original.name).status_code == 409
    assert put(client, base, headers, "a", data).status_code == 200
    assert advance(client, base, headers)["status"] == "completed"
    assert len(pipeline.calls) == 1
    session = next(iter(store._sessions.values()))
    assert session.local_bytes == 0
    assert session.received_bytes == len(data)


@requires_local
def test_local_preview_retry_after_planning(burst_client, tmp_path, monkeypatch):
    client, pipeline, store = burst_client
    data = burst_jpeg()
    original = tmp_path / "preview.jpg"
    original.write_bytes(data)
    base, headers, _ = create(
        client, [burst_frame(0), burst_frame(1)], execution_mode="burst",
    )
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    assert put(client, base, headers, "f0", data, "preview").status_code == 200
    assert local_put(
        client, base, auth, "f1", data, original.name, "preview",
    ).status_code == 200
    real_read = LocalFileRoot.read
    reads = 0

    def fail_second_read(root, reference):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise LocalFileUnavailableError()
        return real_read(root, reference)

    monkeypatch.setattr(LocalFileRoot, "read", fail_second_read)
    pending = advance(client, base, headers)
    assert pending["requested"] == [
        {"frame_id": "f1", "representation_id": "preview", "role": "preview"},
    ]
    assert pending["provisional_frame_ids"] == ["f0"]
    assert pipeline.detector_inputs == 1
    assert advance(client, base, headers) == pending
    assert put(client, base, headers, "f1", b"different", "preview").status_code == 409
    assert put(client, base, headers, "f1", data, "preview").status_code == 200
    result = advance(client, base, headers)
    assert result["status"] == "completed"
    assert pipeline.detector_inputs == 2
    assert result["operation_counts"]["received_bytes"] == len(data) * 2
    assert all(item["status"] == "identified" for item in result["results"])
    session = next(iter(store._sessions.values()))
    assert not session.local_assets
    assert original.read_bytes() == data


@requires_local
def test_local_burst_preview_only_no_uploads(burst_client, tmp_path, monkeypatch):
    client, pipeline, store = burst_client
    data = burst_jpeg()
    original = tmp_path / "preview.jpg"
    original.write_bytes(data)
    base, headers, _ = create(
        client, [burst_frame(0), burst_frame(1)], execution_mode="burst",
    )
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    for index in range(2):
        assert local_put(
            client, base, auth, f"f{index}", data, original.name, "preview",
        ).status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["operation_counts"]["received_bytes"] == 0
    assert final["operation_counts"]["classifier_inputs"] == 1
    assert pipeline.detector_inputs == 2
    session = next(iter(store._sessions.values()))
    assert len(session.local_receipts) == 2
    assert not list(Path(session.directory.name).iterdir())
    assert client.delete(base, headers=headers).status_code == 204
    assert original.read_bytes() == data


@requires_local
def test_http_replaces_local_registration_after_lost_response(batch_client, tmp_path, monkeypatch):
    client, _, store = batch_client
    data = jpeg()
    original = tmp_path / "photo.jpg"
    original.write_bytes(data)
    base, headers, _ = create(client, [frame("a")])
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    assert local_put(client, base, auth, "a", data, original.name).status_code == 200
    assert put(client, base, headers, "a", b"different").status_code == 409
    session = next(iter(store._sessions.values()))
    assert session.local_bytes == len(data)
    assert put(client, base, headers, "a", data).status_code == 200
    assert session.local_bytes == 0
    assert session.received_bytes == len(data)
    assert advance(client, base, headers)["status"] == "completed"
    assert original.read_bytes() == data


def sony_raw(preview):
    tags = ((0x100, 800), (0x101, 800), (0x103, 7), (0x112, 1),
            (0x201, 86), (0x202, len(preview)))
    return (
        b"II" + struct.pack("<HIH", 42, 8, 6)
        + b"".join(struct.pack("<HHII", tag, 4, 1, value) for tag, value in tags)
        + b"\0" * 4 + preview + b"x" * 100000
    )


@requires_local
@pytest.mark.parametrize("replace", [False, True])
def test_local_embedded_previews_use_no_raw_reads_or_staging(
    burst_client, tmp_path, monkeypatch, replace,
):
    client, _, store = burst_client
    preview = burst_jpeg()
    raw = sony_raw(preview)
    frames = [burst_frame(i) for i in range(2)]
    for item in frames:
        item["representations"][1].update(filename="source.ARW", byte_count=len(raw))
    original = tmp_path / "source.ARW"
    original.write_bytes(raw)
    base, headers, _ = create(client, frames, execution_mode="burst")
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)

    def forbid_raw_read(*_args):
        raise AssertionError("preview must not read the entire RAW")

    monkeypatch.setattr(LocalFileRoot, "read", forbid_raw_read)
    for index in range(2):
        response = local_put(
            client, base, auth, f"f{index}", raw, original.name,
            "preview", embedded_preview=True,
        )
        assert response.status_code == 200, response.text
    session = next(iter(store._sessions.values()))
    assert not list(Path(session.directory.name).iterdir())
    if replace:
        assert put(client, base, headers, "f0", b"different", "preview").status_code == 409
        assert put(client, base, headers, "f0", preview, "preview").status_code == 200
    result = advance(client, base, headers)
    assert result["status"] == "completed"
    assert result["operation_counts"]["received_bytes"] == (len(preview) if replace else 0)
    assert result["operation_counts"]["full_decode_attempts"] == 0
    assert all(item["status"] == "identified" for item in result["results"])
    assert all(item["coordinate_space"] == "preview:supplied_preview"
               for item in result["results"])
    assert not list(Path(session.directory.name).iterdir())
    assert original.read_bytes() == raw


@requires_local
def test_invalid_local_embedded_preview_falls_back_to_upload(burst_client, tmp_path, monkeypatch):
    client, _, _ = burst_client
    data = b"not a valid RAW file"
    original = tmp_path / "source.ARW"
    original.write_bytes(data)
    frames = [burst_frame(i) for i in range(2)]
    for item in frames:
        item["representations"][1].update(filename=original.name, byte_count=len(data))
    base, headers, _ = create(client, frames, execution_mode="burst")
    auth = enable_local(client, base, headers, tmp_path, monkeypatch)
    for index in range(2):
        assert local_put(
            client, base, auth, f"f{index}", data, original.name,
            "preview", embedded_preview=True,
        ).status_code == 404
        assert put(client, base, headers, f"f{index}", burst_jpeg(), "preview").status_code == 200
    assert advance(client, base, headers)["status"] == "completed"


def with_render(frame_spec):
    frame_spec["representations"].append({
        "representation_id": "lightroom-render", "role": "rendered",
        "filename": "lightroom-render.jpg",
    })
    return frame_spec


def test_independent_decode_failure_requests_lightroom_render(batch_client):
    client, pipeline, _ = batch_client
    base, headers, _ = create(client, [with_render(frame("a")), with_render(frame("b"))])
    assert put(client, base, headers, "a", jpeg()).status_code == 200
    assert put(client, base, headers, "b", b"unsupported source").status_code == 200
    pending = advance(client, base, headers)
    assert pending["requested"] == [{
        "frame_id": "b", "representation_id": "lightroom-render", "role": "rendered",
    }]
    assert [item["frame_id"] for item in pending["results"]] == ["a"]
    assert len(pipeline.calls) == 1
    assert advance(client, base, headers) == pending
    assert put(client, base, headers, "b", jpeg(), "lightroom-render").status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    assert final["results"][1]["coordinate_space"] == "lightroom-render:full_quality"
    assert final["results"][1]["fallback_reason"] == "lightroom_render"
    assert len(pipeline.calls) == 2


@pytest.mark.parametrize("available", [True, False])
def test_burst_decode_failure_requests_lightroom_render(burst_client, available):
    client, pipeline, _ = burst_client
    item = with_render(burst_frame(0))
    base, headers, _ = create(client, [item], execution_mode="burst")
    assert put(client, base, headers, "f0", burst_jpeg(), "preview").status_code == 200
    pending = advance(client, base, headers)
    assert pending["requested"][0]["role"] == "full"
    assert put(client, base, headers, "f0", b"unsupported source").status_code == 200
    pending = advance(client, base, headers)
    assert pending["requested"] == [{
        "frame_id": "f0", "representation_id": "lightroom-render", "role": "rendered",
    }]
    assert not pending["results"]
    assert pipeline.detector_inputs == 0
    if available:
        assert put(
            client, base, headers, "f0", burst_jpeg(), "lightroom-render",
        ).status_code == 200
    else:
        assert client.post(
            base + "/frames/f0/representations/lightroom-render/unavailable", headers=headers,
        ).status_code == 200
    final = advance(client, base, headers)
    assert final["status"] == "completed"
    result = final["results"][0]
    assert result["fallback_reason"] == "lightroom_render"
    if available:
        assert result["coordinate_space"] == "lightroom-render:full_quality"
        assert pipeline.detector_inputs == 1
    else:
        assert result["status"] == "failed"
        assert pipeline.detector_inputs == 0
