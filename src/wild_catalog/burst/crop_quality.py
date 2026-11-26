"""Noise-resistant local detail measurement for detector crops.

This measures image detail, not animal presence or species identity. Small
or invalid crops are unscored, rather than assumed to be blurry.
"""
import numpy as np
from PIL import Image, ImageFilter

from wild_catalog.core.types import BoundingBox


def crop_detail(image: Image.Image, box: BoundingBox) -> float | None:
    if not (
        0 <= box.xmin < box.xmax <= image.width
        and 0 <= box.ymin < box.ymax <= image.height
        and min(box.width, box.height) >= 96
    ):
        return None
    # Preserve aspect ratio and never enlarge source pixels. Area averaging
    # attenuates RAW noise before measuring spatially coherent edges.
    with image.crop((box.xmin, box.ymin, box.xmax, box.ymax)) as crop:
        crop.thumbnail((256, 256), Image.Resampling.BOX)
        if min(crop.size) < 32:
            return None
        with crop.convert("L") as gray, gray.filter(ImageFilter.GaussianBlur(1.0)) as smooth:
            values = np.asarray(smooth, dtype=np.float32) / 255.0
    dx = (values[1:-1, 2:] - values[1:-1, :-2]) / 2
    dy = (values[2:, 1:-1] - values[:-2, 1:-1]) / 2
    gradient = np.hypot(dx, dy)
    # A small sharply focused eye or shell detail must protect the crop.
    # Use the strongest local tile, not an average over blurred background.
    tiles = [
        float(np.quantile(tile, 0.9))
        for rows in np.array_split(gradient, 4, axis=0)
        for tile in np.array_split(rows, 4, axis=1)
    ]
    return max(tiles)
