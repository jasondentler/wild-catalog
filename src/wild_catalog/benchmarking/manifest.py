"""Private, local-only benchmark manifest. Paths never appear in reports."""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

Split = Literal["development", "holdout"]
Box = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class Annotation:
    box: Box
    accepted_taxon_id: int | None
    track_id: str


@dataclass(frozen=True, slots=True)
class Frame:
    frame_id: str
    encounter_id: str
    split: Split
    path: Path
    subjects: tuple[Annotation, ...]
    captured_at: datetime | None = None
    preview_path: Path | None = None
    preview_subjects: tuple[Annotation, ...] | None = None
    camera_id: str | None = None
    session_id: str | None = None
    burst_id: str | None = None
    fractional_digits: int | None = None
    gps: tuple[float, float] | None = None
    gps_absent: bool = False


def _identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _annotation(item: dict) -> Annotation:
    box = item["box"]
    if (
        not isinstance(box, list)
        or len(box) != 4
        or any(type(x) is not int for x in box)
        or min(box) < 0
        or box[0] >= box[2]
        or box[1] >= box[3]
    ):
        raise ValueError("Invalid annotation box")
    taxon = item.get("accepted_taxon_id")
    if taxon is not None and (type(taxon) is not int or taxon <= 0):
        raise ValueError("accepted_taxon_id must be a positive integer or null")
    return Annotation(tuple(box), taxon, _identifier(item["track_id"], "track_id"))


def load_manifest(path: Path) -> tuple[Frame, ...]:
    """Load a version-1 manifest; each encounter belongs to exactly one split.

    Frame order is manifest order. Empty subject lists explicitly mean no animals;
    missing subject lists are rejected rather than interpreted as empty frames.
    Relative image paths resolve relative to the manifest, not the working directory.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or not isinstance(data.get("frames"), list):
        raise ValueError("Expected manifest schema_version 1 and frames list")
    seen: set[str] = set()
    splits: dict[str, Split] = {}
    frames: list[Frame] = []
    for item in data["frames"]:
        frame_id = _identifier(item["frame_id"], "frame_id")
        encounter = _identifier(item["encounter_id"], "encounter_id")
        split = item["split"]
        if split not in ("development", "holdout"):
            raise ValueError("Invalid split")
        if frame_id in seen:
            raise ValueError("Duplicate frame_id")
        if splits.setdefault(encounter, split) != split:
            raise ValueError("Encounter crosses development and holdout splits")
        seen.add(frame_id)
        if not isinstance(item["subjects"], list):
            raise ValueError("subjects must be an explicit list")
        subjects = tuple(_annotation(s) for s in item["subjects"])
        if len({s.track_id for s in subjects}) != len(subjects):
            raise ValueError("Duplicate subject track in a single frame")
        preview_path = item.get("preview_path")
        preview_subjects = item.get("preview_subjects")
        if (preview_path is None) != (preview_subjects is None):
            raise ValueError("Preview path and separate preview annotations required")
        preview_truth = None
        if preview_subjects is not None:
            if not isinstance(preview_subjects, list):
                raise ValueError("preview_subjects must be an explicit list")
            preview_truth = tuple(_annotation(s) for s in preview_subjects)
            full_tracks = {s.track_id: s.accepted_taxon_id for s in subjects}
            preview_tracks = {s.track_id: s.accepted_taxon_id for s in preview_truth}
            if len(preview_tracks) != len(preview_truth) or preview_tracks != full_tracks:
                raise ValueError("Preview annotations must cover the same subjects and taxa")
        capture = item.get("captured_at")
        digits = item.get("fractional_digits")
        if digits is not None and (type(digits) is not int or not 0 <= digits <= 6):
            raise ValueError("Invalid fractional_digits")
        if digits is not None and capture is None:
            raise ValueError("Timestamp precision requires a timestamp")
        gps = item.get("gps")
        gps_absent = item.get("gps_absent", False)
        if type(gps_absent) is not bool:
            raise ValueError("gps_absent must be a boolean")
        if gps is not None and (
            not isinstance(gps, list) or len(gps) != 2
            or any(type(value) not in (int, float) for value in gps)
            or not -90 <= gps[0] <= 90 or not -180 <= gps[1] <= 180
            or gps_absent
        ):
            raise ValueError("Invalid GPS context")
        frames.append(Frame(
            frame_id=frame_id,
            encounter_id=encounter,
            split=split,
            path=path.parent / _identifier(item["path"], "path"),
            subjects=subjects,
            captured_at=datetime.fromisoformat(capture) if capture is not None else None,
            preview_path=path.parent / _identifier(preview_path, "preview_path")
            if preview_path is not None else None,
            preview_subjects=preview_truth,
            camera_id=item.get("camera_id"),
            session_id=item.get("session_id"),
            burst_id=item.get("burst_id"),
            fractional_digits=digits,
            gps=tuple(gps) if gps is not None else None,
            gps_absent=gps_absent,
        ))
    if not frames:
        raise ValueError("Manifest contains no frames")
    return tuple(frames)
