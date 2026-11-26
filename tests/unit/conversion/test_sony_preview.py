import struct
from io import BytesIO

import pytest
from PIL import Image

from wild_catalog.conversion.preview import PreviewUnavailableError
from wild_catalog.conversion.sony_preview import extract_sony_preview


def jpeg(orientation=None):
    with Image.new("RGB", (800, 640), "gray") as image, BytesIO() as buffer:
        options = {}
        if orientation is not None:
            exif = image.getexif()
            exif[274] = orientation
            options["exif"] = exif
        image.save(buffer, "JPEG", **options)
        return buffer.getvalue()


def arw(content, orientation=1, order="<", offset=86, next_ifd=0):
    tags = ((0x100, 800), (0x101, 640), (0x103, 7), (0x112, orientation),
            (0x201, offset), (0x202, len(content)))
    header = (b"II" if order == "<" else b"MM") + struct.pack(order + "HIH", 42, 8, 6)
    return (
        header + b"".join(struct.pack(order + "HHII", tag, 4, 1, value)
                          for tag, value in tags)
        + struct.pack(order + "I", next_ifd) + content
    )


@pytest.mark.parametrize("order", ["<", ">"])
def test_reads_only_declared_preview(order):
    content = jpeg()
    raw = arw(content, order=order) + b"x" * 100000

    class CountingStream(BytesIO):
        total = 0

        def read(self, size=-1):
            assert size >= 0
            result = super().read(size)
            self.total += len(result)
            return result

    with CountingStream(raw) as stream:
        assert extract_sony_preview(stream, len(raw)) == content
        assert stream.total == len(content) + 86


def test_injects_same_orientation_segment_as_crush_catalog():
    content = jpeg()
    raw = arw(content, orientation=6)
    result = extract_sony_preview(BytesIO(raw), len(raw))
    assert result[:2] + result[38:] == content
    with Image.open(BytesIO(result)) as image:
        assert image.getexif()[274] == 6


def test_preserves_matching_embedded_orientation():
    content = jpeg(6)
    raw = arw(content, orientation=6)
    assert extract_sony_preview(BytesIO(raw), len(raw)) == content


@pytest.mark.parametrize("raw", [
    b"not TIFF", arw(jpeg(), offset=999999), arw(jpeg(), next_ifd=8),
    arw(jpeg(8), orientation=6), arw(jpeg()[:-1]), arw(jpeg(), orientation=9),
])
def test_rejects_unsupported_or_ambiguous_previews(raw):
    with pytest.raises(PreviewUnavailableError):
        extract_sony_preview(BytesIO(raw), len(raw))
