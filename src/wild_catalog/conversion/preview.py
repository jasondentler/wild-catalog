"""Extract an embedded RAW preview without running a RAW demosaic.

A preview is not a developed Lightroom rendition. The returned image has its own
pixel coordinate space and no assumed transform to the original or edited image.
"""

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps


@dataclass(frozen=True, slots=True)
class EmbeddedPreview:
    image: Image.Image
    orientation_applied: bool
    coordinate_space: str = "embedded_preview"


class PreviewUnavailableError(Exception):
    """An embedded preview cannot safely satisfy the requested representation."""


def _default_reader(path: str) -> Any:
    import rawpy

    return rawpy.imread(path)


def _check_source_size(path: Path, max_bytes: int) -> None:
    if path.stat().st_size > max_bytes:
        raise PreviewUnavailableError("Source exceeds byte limit")


def _check_pixels(width: int, height: int, max_pixels: int) -> None:
    if width * height > max_pixels:
        raise PreviewUnavailableError("Preview exceeds pixel limit")


def _check_bytes(content: bytes, max_bytes: int) -> None:
    if len(content) > max_bytes:
        raise PreviewUnavailableError("Preview exceeds byte limit")


def extract_embedded_preview(
    path: Path,
    *,
    max_pixels: int,
    max_bytes: int,
    reader: Callable[[str], Any] = _default_reader,
) -> EmbeddedPreview:
    """Read a caller-authorized local file; never expose this as a path-based API.

    Limits apply to the source size and decoded preview dimensions. A missing or
    inadequate preview must lead to an explicit fallback in the calling pipeline.
    """
    if max_pixels <= 0 or max_bytes <= 0:
        raise ValueError("Limits must be positive")
    try:
        _check_source_size(path, max_bytes)
        with reader(str(path)) as raw:
            thumbnail = raw.extract_thumb()
            kind = thumbnail.format.name
            if kind == "JPEG":
                _check_bytes(thumbnail.data, max_bytes)
                with Image.open(BytesIO(thumbnail.data)) as source:
                    _check_pixels(source.width, source.height, max_pixels)
                    orientation = source.getexif().get(274, 1)
                    with ImageOps.exif_transpose(source) as oriented:
                        image = oriented.convert("RGB")
                applied = orientation in (2, 3, 4, 5, 6, 7, 8)
            elif kind == "BITMAP":
                height, width = thumbnail.data.shape[:2]
                _check_pixels(width, height, max_pixels)
                with Image.fromarray(thumbnail.data) as source:
                    image = source.convert("RGB")
                applied = False
            else:
                raise PreviewUnavailableError("Unsupported embedded preview format")
            return EmbeddedPreview(image=image, orientation_applied=applied)
    except PreviewUnavailableError:
        raise
    except Exception as exc:
        raise PreviewUnavailableError("Unable to extract embedded preview") from exc


def extract_embedded_preview_bytes(
    path: Path,
    *,
    max_pixels: int,
    max_bytes: int,
    reader: Callable[[str], Any] = _default_reader,
) -> bytes:
    """Return embedded JPEG bytes unchanged, retaining their EXIF orientation.

    The downstream Pillow converter applies EXIF orientation on decode. Bitmap
    thumbnails have no equivalent encoded source; encode them as JPEG once.
    """
    if max_pixels <= 0 or max_bytes <= 0:
        raise ValueError("Limits must be positive")
    try:
        _check_source_size(path, max_bytes)
        with reader(str(path)) as raw:
            thumbnail = raw.extract_thumb()
            kind = thumbnail.format.name
            if kind == "JPEG":
                content = bytes(thumbnail.data)
                _check_bytes(content, max_bytes)
                with Image.open(BytesIO(content)) as source:
                    if source.format != "JPEG":
                        raise PreviewUnavailableError("Invalid JPEG preview")
                    _check_pixels(source.width, source.height, max_pixels)
                # Header checked here; full decoding and orientation occur
                # at the receiver. A corrupt payload must escalate there.
                return content
            if kind == "BITMAP":
                height, width = thumbnail.data.shape[:2]
                _check_pixels(width, height, max_pixels)
                with Image.fromarray(thumbnail.data) as source:
                    with source.convert("RGB") as image, BytesIO() as stream:
                        image.save(stream, "JPEG", quality=95)
                        content = stream.getvalue()
                _check_bytes(content, max_bytes)
                return content
            raise PreviewUnavailableError("Unsupported embedded preview format")
    except PreviewUnavailableError:
        raise
    except Exception as exc:
        raise PreviewUnavailableError("Unable to extract embedded preview") from exc
