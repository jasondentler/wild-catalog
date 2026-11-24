import json

import pytest

from wild_catalog.benchmarking.candidate import frame_spec, run_candidate, score_results
from wild_catalog.benchmarking.manifest import Annotation, Frame, load_manifest
from wild_catalog.identify_pipeline.batch_models import (
    BatchFrameResult,
    BatchObject,
    TaxonHypothesis,
)


def make_frame(tmp_path, frame_id="f1", **kwargs):
    return Frame(
        frame_id, "e1", "holdout", tmp_path / "source.ARW",
        (Annotation((100, 100, 300, 300), 42, "bird"),),
        preview_path=tmp_path / "preview.jpg",
        preview_subjects=(Annotation((10, 10, 30, 30), 42, "bird"),),
        **kwargs,
    )


def result(frame_id, box=(10, 10, 30, 30), taxon=42, **kwargs):
    obj = BatchObject(
        bounding_box=box,
        predictions=(TaxonHypothesis(
            confidence=0.9, taxonomy=(), common_names=(),
            canonical_namespace="inaturalist", canonical_taxon_id=taxon,
        ),),
        identification_provenance="propagated",
        track_id="track-1",
        **kwargs,
    )
    return BatchFrameResult(
        frame_id=frame_id, status="identified", coordinate_space="preview:supplied_preview",
        width=100, height=100, objects=(obj,),
    )


def test_preview_ground_truth_uses_its_own_coordinates(tmp_path):
    frame = make_frame(tmp_path)
    report = score_results([frame], [result("f1")], threshold=0.5, top_k=5)
    assert report["rates"]["detection_recall"] == 1
    assert report["new_subjects"] == 1
    assert report["missed_new_subjects"] == 0
    assert report["encounters"]["e1"]["counts"]["ground_truth"] == 1
    assert report["rates"]["top1_end_to_end"] == 1
    assert report["propagated_objects"] == 1
    assert report["propagated_false_presence"] == 0


def test_propagation_errors_and_review_flags(tmp_path):
    frames = [make_frame(tmp_path, f"f{i}") for i in range(3)]
    results = [
        result("f0", taxon=43, review_required=True),
        result("f1", box=(50, 50, 70, 70)),
        BatchFrameResult(frame_id="f2", status="failed", error_code="missing"),
    ]
    report = score_results(frames, results, threshold=0.5, top_k=5)
    assert report["propagated_wrong_taxon"] == 1
    assert report["propagated_false_presence"] == 1
    assert report["review_required_objects"] == 1
    assert report["failed_frames"] == 1
    assert report["rates"]["detection_recall"] == pytest.approx(1 / 3)


def test_mixed_truth_track_is_counted(tmp_path):
    first = make_frame(tmp_path)
    second = Frame(
        "f2", "e2", "holdout", first.path, first.subjects,
        preview_path=first.preview_path, preview_subjects=first.preview_subjects,
    )
    report = score_results(
        [first, second], [result("f1"), result("f2")], threshold=0.5, top_k=5,
    )
    assert report["mixed_truth_tracks"] == 1
    assert report["new_subjects"] == 2
    assert len(report["encounters"]) == 2


def test_manifest_requires_matching_subjects_in_preview(tmp_path):
    path = tmp_path / "manifest.json"
    frame = {
        "frame_id": "f1", "encounter_id": "e1", "split": "holdout",
        "path": "source.ARW", "preview_path": "preview.jpg",
        "subjects": [{"box": [1, 2, 3, 4], "track_id": "t", "accepted_taxon_id": 42}],
        "preview_subjects": [],
    }
    path.write_text(json.dumps({"schema_version": 1, "frames": [frame]}))
    with pytest.raises(ValueError, match="same subjects"):
        load_manifest(path)
    frame["preview_subjects"] = frame["subjects"]
    frame["gps_absent"] = True
    path.write_text(json.dumps({"schema_version": 1, "frames": [frame]}))
    loaded = load_manifest(path)[0]
    assert loaded.preview_path == tmp_path / "preview.jpg"
    spec = frame_spec(loaded)
    assert spec.gps_absent
    assert spec.preview_spec().filename == "preview.jpg"
    assert spec.burst_id is None


def test_missing_files_are_failed_not_absent(tmp_path):
    frame = make_frame(tmp_path, gps_absent=True)
    report = run_candidate([frame], None, None)
    assert report["failed_frames"] == 1
    assert report["rates"]["detection_recall"] == 0
    assert report["full_asset_requests"] == 1
    assert report["input_bytes"] == 0
    assert report["missed_new_subjects"] == 1
