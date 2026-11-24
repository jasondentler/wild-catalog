"""Bounded review crops from the exact finalized analyzed representation."""

import logging
from collections.abc import Callable
from io import BytesIO

from PIL import Image

from wild_catalog.identify_pipeline.batch_models import BatchFrameResult

logger = logging.getLogger(__name__)
ReviewImageSink = Callable[[BatchFrameResult, Image.Image], None]
MAX_REVIEW_IMAGE_BYTES = 512 * 1024
MAX_REVIEW_DIMENSION = 1024


def encode_review_crop(
    image: Image.Image, box: tuple[int, int, int, int],
) -> bytes | None:
    """Do not pad out-of-bounds detections or retain original image metadata."""
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= image.width and 0 <= y0 < y1 <= image.height):
        return None
    try:
        with image.crop(box) as crop:
            crop.thumbnail((MAX_REVIEW_DIMENSION, MAX_REVIEW_DIMENSION))
            with crop.convert("RGB") as rgb:
                # Construct a clean pixel-only image, removing EXIF/ICC metadata.
                with Image.new("RGB", rgb.size) as clean:
                    clean.paste(rgb)
                    for quality in (85, 65, 45):
                        with BytesIO() as output:
                            clean.save(output, format="JPEG", quality=quality)
                            if output.tell() <= MAX_REVIEW_IMAGE_BYTES:
                                return output.getvalue()
    except (OSError, ValueError, MemoryError) as exc:
        logger.info("Review image unavailable: %s", type(exc).__name__)
    return None
