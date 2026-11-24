"""Frame-local detector evidence and conservative preview adequacy checks."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import isfinite

import numpy as np
from PIL import Image

from wild_catalog.core.types import BoundingBox, Detection

NormalizedBox = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class VerificationPolicy:
    # Provisional thresholds; real RAW recall must be established before release.
    min_confidence: float = 0.6
    min_crop_side: int = 96
    min_preview_side: int = 640
    min_texture: float = 0.025
    max_preview_overflow_px: int = 2

    def __post_init__(self) -> None:
        if (
            not 0 <= self.min_confidence <= 1
            or self.min_crop_side < 1
            or self.min_preview_side < 1
            or not isfinite(self.min_texture)
            or self.min_texture < 0
            or self.max_preview_overflow_px < 0
        ):
            raise ValueError("Invalid verification policy")


@dataclass(frozen=True, slots=True)
class SubjectObservation:
    detection: Detection
    normalized_box: NormalizedBox
    appearance: tuple[float, ...]
    reusable: bool
    geometry_clipped: bool = False


@dataclass(frozen=True, slots=True)
class VerifiedFrame:
    frame_id: str
    dimensions: tuple[int, int]
    subjects: tuple[SubjectObservation, ...]
    requires_full_quality: bool
    requires_independent: bool
    reasons: tuple[str, ...]


def _valid_box(box: BoundingBox, width: int, height: int) -> bool:
    return 0 <= box.xmin < box.xmax <= width and 0 <= box.ymin < box.ymax <= height


def _appearance(image: Image.Image, box: BoundingBox) -> tuple[tuple[float, ...], float]:
    with image.crop((box.xmin, box.ymin, box.xmax, box.ymax)) as crop:
        with crop.convert("RGB") as rgb:
            with rgb.resize((16, 16), Image.Resampling.BILINEAR) as thumbnail:
                values = np.asarray(thumbnail, dtype=np.float32) / 255
    # Retain spatial structure. Flat crops or crops dominated by uniform color
    # cannot establish a useful appearance match.
    luminance = values @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    return tuple(float(value) for value in values.ravel()), float(np.std(luminance))


def verify_frame(
    frame_id: str,
    image: Image.Image,
    detections: Sequence[Detection],
    *,
    is_preview: bool,
    policy: VerificationPolicy | None = None,
) -> VerifiedFrame:
    """Use current-frame detections only, retaining actual pixel geometry.

    Empty or insufficient preview evidence requests higher detail, not a
    definitive absence. Adequate preview evidence is still subject to empirical
    detection-recall validation; no tracker can rule out an unseen new animal.
    """
    policy = policy or VerificationPolicy()
    width, height = image.size
    reasons: list[str] = []
    subjects: list[SubjectObservation] = []
    if is_preview and min(width, height) < policy.min_preview_side:
        reasons.append("small_preview")
    if is_preview and not detections:
        reasons.append("empty_preview")

    for detection in detections:
        box = detection.box
        clipped = False
        if not _valid_box(box, width, height):
            overflow = max(0, -box.xmin, -box.ymin, box.xmax - width, box.ymax - height)
            minor = overflow <= policy.max_preview_overflow_px
            if is_preview and not minor:
                reasons.append("invalid_geometry")
                continue
            # Minor rounding overflow is not itself evidence of a poor crop.
            # Larger full-quality repairs remain ineligible for reuse.
            box = BoundingBox(
                max(0, box.xmin), max(0, box.ymin),
                min(width, box.xmax), min(height, box.ymax),
            )
            if not _valid_box(box, width, height):
                reasons.append("invalid_geometry")
                continue
            detection = replace(detection, box=box)
            if not is_preview:
                reasons.append("clipped_geometry")
            clipped = True
        appearance, texture = _appearance(image, box)
        reusable = not clipped or is_preview
        if detection.confidence < policy.min_confidence:
            reasons.append("low_detection_confidence")
            reusable = False
        if min(box.width, box.height) < policy.min_crop_side:
            reasons.append("small_subject")
            reusable = False
        if texture < policy.min_texture:
            reasons.append("weak_appearance")
            reusable = False
        subjects.append(SubjectObservation(
            detection=detection,
            normalized_box=(
                box.xmin / width, box.ymin / height,
                box.xmax / width, box.ymax / height,
            ),
            appearance=appearance,
            reusable=reusable,
            geometry_clipped=clipped,
        ))

    unique_reasons = tuple(dict.fromkeys(reasons))
    return VerifiedFrame(
        frame_id=frame_id,
        dimensions=(width, height),
        subjects=tuple(subjects),
        requires_full_quality=is_preview and bool(unique_reasons),
        requires_independent=bool(unique_reasons),
        reasons=unique_reasons,
    )
