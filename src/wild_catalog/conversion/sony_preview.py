"""Seek-only Sony ARW preview extraction, matching Crush Catalog's RawPreview.

Only the declared compression-7 top-level IFD JPEG is eligible. Do not scan
for JPEG markers in arbitrary RAW bytes or decode the sensor data.
"""

from io import BytesIO
from typing import BinaryIO

from PIL import Image

from wild_catalog.conversion.preview import PreviewUnavailableError

MAX_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 11648 * 8742
TAGS = frozenset((0x100, 0x101, 0x103, 0x112, 0x201, 0x202))


def _invalid() -> PreviewUnavailableError:
    return PreviewUnavailableError("Sony embedded preview unavailable")


def extract_sony_preview(stream: BinaryIO, size: int) -> bytes:
    """Return the original JPEG, adding orientation only when required."""

    def read(offset: int, count: int) -> bytes:
        if offset < 0 or count < 0 or offset + count > size:
            raise _invalid()
        stream.seek(offset)
        data = stream.read(count)
        if len(data) != count:
            raise _invalid()
        return data

    header = read(0, 8)
    if header[:2] not in (b"II", b"MM"):
        raise _invalid()
    order = "little" if header[:2] == b"II" else "big"

    def uint(data: bytes) -> int:
        return int.from_bytes(data, order)

    if uint(header[2:4]) != 42:
        raise _invalid()
    offset = uint(header[4:])
    seen = set()
    candidates = []
    root_orientation = None
    for index in range(16):
        if not offset:
            break
        if offset < 8 or offset in seen:
            raise _invalid()
        seen.add(offset)
        count = uint(read(offset, 2))
        if count > 4096:
            raise _invalid()
        entries = read(offset + 2, count * 12 + 4)
        tags = {}
        for pos in range(0, count * 12, 12):
            entry = entries[pos:pos + 12]
            tag = uint(entry[:2])
            if tag not in TAGS:
                continue
            kind = uint(entry[2:4])
            if tag in tags or uint(entry[4:8]) != 1 or kind not in (3, 4):
                raise _invalid()
            tags[tag] = uint(entry[8:10] if kind == 3 else entry[8:12])
        orientation = tags.get(0x112)
        if orientation is not None and not 1 <= orientation <= 8:
            raise _invalid()
        if index == 0:
            root_orientation = orientation
        width, height = tags.get(0x100, 0), tags.get(0x101, 0)
        if tags.get(0x103) == 7 and min(width, height) >= 640:
            if width * height <= MAX_PIXELS:
                candidates.append(tags)
        offset = uint(entries[-4:])
    if offset or len(candidates) != 1:
        raise _invalid()
    tags = candidates[0]
    start, length = tags.get(0x201, 0), tags.get(0x202, 0)
    orientation = tags.get(0x112)
    if (
        start < 8 or not 4 <= length <= MAX_BYTES
        or orientation is None or root_orientation not in (None, orientation)
    ):
        raise _invalid()
    content = read(start, length)
    if not content.startswith(b"\xff\xd8") or not content.endswith(b"\xff\xd9"):
        raise _invalid()
    try:
        with Image.open(BytesIO(content)) as image:
            if image.format != "JPEG" or image.size != (tags[0x100], tags[0x101]):
                raise _invalid()
            exif = image.getexif()
            embedded = exif.get(274)
            # An EXIF segment with no orientation is treated as orientation 1
            # by the Lightroom-side extractor.
            if embedded is None and "exif" in image.info:
                embedded = 1
            if embedded not in (None, orientation):
                raise _invalid()
    except PreviewUnavailableError:
        raise
    except Exception:
        raise _invalid() from None
    if embedded is None and orientation != 1:
        exif_bytes = b"Exif\0\0II" + bytes((
            42, 0, 8, 0, 0, 0, 1, 0,
            0x12, 0x01, 3, 0, 1, 0, 0, 0, orientation, 0, 0, 0,
            0, 0, 0, 0,
        ))
        content = content[:2] + bytes((255, 225, 0, len(exif_bytes) + 2)) + exif_bytes + content[2:]
    if len(content) > MAX_BYTES:
        raise _invalid()
    return content
