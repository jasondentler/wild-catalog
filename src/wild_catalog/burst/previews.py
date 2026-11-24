"""Low-cost preview descriptors; never evidence of individual identity."""

from dataclasses import dataclass

import numpy as np
from PIL import Image

THUMBNAIL_SIZE = 64
MIN_PREVIEW_SIDE = 64


@dataclass(frozen=True, slots=True)
class PreviewFeatures:
    aspect_ratio: float
    pixels: tuple[float, ...]
    sharpness: float


def describe_preview(image: Image.Image) -> PreviewFeatures | None:
    width, height = image.size
    if min(width, height) < MIN_PREVIEW_SIDE:
        return None

    # Use a fixed sampling scale so image dimensions alone do not improve the
    # score. This is a whole-frame blur proxy, not subject/eye sharpness.
    with image.convert("RGB") as rgb:
        with rgb.resize(
            (THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.BILINEAR,
        ) as thumbnail:
            values = np.asarray(thumbnail, dtype=np.float32) / 255.0

    luminance = values @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    center = luminance[1:-1, 1:-1]
    laplacian = (
        luminance[:-2, 1:-1] + luminance[2:, 1:-1]
        + luminance[1:-1, :-2] + luminance[1:-1, 2:] - 4 * center
    )
    # Bound descriptor size: compare coarse spatial color structure, not just
    # a histogram. Scene motion can cause a conservative split.
    coarse = values.reshape(8, 8, 8, 8, 3).mean(axis=(1, 3))
    return PreviewFeatures(
        aspect_ratio=width / height,
        pixels=tuple(float(value) for value in coarse.ravel()),
        sharpness=float(np.mean(laplacian ** 2)),
    )


def preview_distance(first: PreviewFeatures, second: PreviewFeatures) -> float:
    """Mean absolute RGB difference, in [0, 1]; incompatible aspect is distinct."""
    if abs(first.aspect_ratio / second.aspect_ratio - 1.0) > 0.05:
        return 1.0
    return float(np.mean(np.abs(np.asarray(first.pixels) - np.asarray(second.pixels))))
