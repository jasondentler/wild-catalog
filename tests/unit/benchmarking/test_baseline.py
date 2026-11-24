import asyncio
import json
from pathlib import Path

import pytest

from wild_catalog.benchmarking.evaluation import Counts, Observation, evaluate, iou
from wild_catalog.benchmarking.manifest import Annotation, Frame, load_manifest
from wild_catalog.benchmarking.metrics import Metrics
from wild_catalog.benchmarking.runner import run_reference


def test_manifest_preserves_empty_frames_and_precision(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "frames": [
        {"frame_id": "a", "encounter_id": "e", "split": "holdout", "path": "a.ARW",
         "subjects": [], "captured_at": "2026-01-01T12:00:00.123-06:00"},
        {"frame_id": "b", "encounter_id": "e", "split": "holdout", "path": "b.ARW",
         "subjects": [{"box": [1, 2, 3, 4], "track_id": "bird", "accepted_taxon_id": 10}]},
    ]}))
    frames = load_manifest(path)
    assert frames[0].path == tmp_path / "a.ARW"
    assert frames[0].subjects == ()
    assert frames[0].captured_at.microsecond == 123000
    assert frames[1].subjects[0].accepted_taxon_id == 10


@pytest.mark.parametrize("duplicate, split", [(True, "holdout"), (False, "development")])
def test_manifest_rejects_duplicates_and_split_leakage(tmp_path, duplicate, split):
    path = tmp_path / "manifest.json"
    frame = {"frame_id": "a", "encounter_id": "e", "split": "holdout",
             "path": "a.ARW", "subjects": []}
    other = dict(frame, frame_id="a" if duplicate else "b", split=split)
    path.write_text(json.dumps({"schema_version": 1, "frames": [frame, other]}))
    with pytest.raises(ValueError):
        load_manifest(path)


def test_matching_reassigns_for_maximum_cardinality():
    truth = (Annotation((0, 0, 10, 10), 1, "a"), Annotation((5, 0, 15, 10), 2, "b"))
    obs = (Observation((0, 0, 13, 10), (2,)), Observation((0, 0, 6, 10), (1,)))
    assert iou(truth[0].box, obs[0].box) > iou(truth[0].box, obs[1].box)
    counts = evaluate(truth, obs, threshold=0.5)
    assert counts.matched == counts.top1_correct == 2


def test_unknown_taxon_and_empty_denominators():
    truth = (Annotation((0, 0, 10, 10), None, "a"),)
    obs = (Observation((0, 0, 10, 10), (1,)),)
    counts = evaluate(truth, obs)
    assert counts.rates()["detection_recall"] == 1
    assert counts.rates()["top1_end_to_end"] is None
    assert Counts().rates()["detection_precision"] is None


def test_failed_frames_count_in_end_to_end_denominator():
    annotation = Annotation((0, 0, 10, 10), 3, "a")
    frames = tuple(Frame(str(i), "e", "holdout", Path("private.ARW"), (annotation,))
                   for i in range(2))

    async def identify(frame):
        if frame.frame_id == "1":
            raise RuntimeError("private path should not appear")
        return (Observation(annotation.box, (None, 3)),)

    report = asyncio.run(run_reference(frames, identify))
    assert report["failed_frames"] == 1
    assert report["new_subjects"] == 1
    assert report["missed_new_subjects"] == 0
    assert report["encounters"]["e"]["counts"]["ground_truth"] == 2
    assert report["rates"]["detection_recall"] == 0.5
    assert report["rates"]["topk_end_to_end"] == 0.5
    assert report["rates"]["top1_end_to_end"] == 0
    assert "private" not in json.dumps(report)


def test_metrics_count_invocations_inputs_errors_and_duration():
    clock = iter((10, 20, 30, 45))
    metrics = Metrics(clock=lambda: next(clock))
    with metrics.stage("classifier", inputs=4):
        pass
    with pytest.raises(RuntimeError), metrics.stage("classifier", inputs=2):
        raise RuntimeError
    assert metrics.calls == {"classifier": 2}
    assert metrics.inputs == {"classifier": 6}
    assert metrics.duration_ns == {"classifier": 25}
    assert metrics.errors == {"classifier": 1}
