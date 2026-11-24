from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from PIL import Image

from wild_catalog.conversion.capture_time import parse_capture_time
from wild_catalog.conversion.preview import (
    PreviewUnavailableError,
    extract_embedded_preview,
    extract_embedded_preview_bytes,
)


def test_capture_time_keeps_fraction_and_offset():
    parsed = parse_capture_time("2026:01:01 12:00:01", "123", "-06:00")
    assert parsed.value.microsecond == 123000
    assert parsed.value.utcoffset() == timedelta(hours=-6)
    assert parsed.fractional_digits == 3
    assert parsed.offset_known


def test_missing_invalid_metadata_does_not_invent_precision():
    assert parse_capture_time("bad") is None
    parsed = parse_capture_time("2026:01:01 12:00:01", "invalid", "+99:00")
    assert parsed.value.tzinfo is None
    assert parsed.fractional_digits == 0
    assert not parsed.offset_known


def _reader(kind, data):
    raw = MagicMock()
    raw.extract_thumb.return_value = SimpleNamespace(format=SimpleNamespace(name=kind), data=data)
    context = MagicMock()
    context.__enter__.return_value = raw
    return raw, MagicMock(return_value=context)


def test_jpeg_preview_orients_and_never_demosaics(tmp_path):
    path = tmp_path / "sample.ARW"
    path.write_bytes(b"fake raw")
    buffer = BytesIO()
    image = Image.new("RGB", (4, 8))
    exif = image.getexif()
    exif[274] = 6
    image.save(buffer, format="JPEG", exif=exif)
    raw, reader = _reader("JPEG", buffer.getvalue())
    preview = extract_embedded_preview(path, max_pixels=32, max_bytes=10000, reader=reader)
    assert preview.image.size == (8, 4)
    assert preview.orientation_applied
    assert preview.coordinate_space == "embedded_preview"
    raw.postprocess.assert_not_called()


def test_bitmap_preview_and_limits(tmp_path):
    path = tmp_path / "sample.NEF"
    path.write_bytes(b"fake raw")
    raw, reader = _reader("BITMAP", np.zeros((4, 5, 3), dtype=np.uint8))
    preview = extract_embedded_preview(path, max_pixels=20, max_bytes=100, reader=reader)
    assert preview.image.size == (5, 4)
    assert not preview.orientation_applied
    with pytest.raises(PreviewUnavailableError, match="pixel"):
        extract_embedded_preview(path, max_pixels=19, max_bytes=100, reader=reader)
    raw.postprocess.assert_not_called()


def test_missing_preview_is_explicit(tmp_path):
    path = tmp_path / "sample.CR3"
    path.write_bytes(b"fake raw")
    raw, reader = _reader("JPEG", b"")
    raw.extract_thumb.side_effect = RuntimeError("no thumb")
    with pytest.raises(PreviewUnavailableError):
        extract_embedded_preview(path, max_pixels=100, max_bytes=100, reader=reader)
    raw.postprocess.assert_not_called()

def test_encoded_preview_preserves_jpeg_and_orientation(tmp_path):
    path = tmp_path / "sample.ARW"
    path.write_bytes(b"fake raw")
    with Image.new("RGB", (4, 8)) as image, BytesIO() as buffer:
        exif = image.getexif()
        exif[274] = 6
        image.save(buffer, format="JPEG", exif=exif)
        data = buffer.getvalue()
    raw, reader = _reader("JPEG", data)
    encoded = extract_embedded_preview_bytes(
        path, max_pixels=32, max_bytes=10000, reader=reader,
    )
    assert encoded == data
    with Image.open(BytesIO(encoded)) as image:
        assert image.getexif()[274] == 6
    raw.postprocess.assert_not_called()
    with pytest.raises(PreviewUnavailableError, match="pixel"):
        extract_embedded_preview_bytes(
            path, max_pixels=31, max_bytes=10000, reader=reader,
        )


def test_encoded_bitmap_preview_and_byte_limit(tmp_path):
    path = tmp_path / "sample.ARW"
    path.write_bytes(b"fake raw")
    raw, reader = _reader("BITMAP", np.zeros((4, 5, 3), dtype=np.uint8))
    encoded = extract_embedded_preview_bytes(
        path, max_pixels=20, max_bytes=10000, reader=reader,
    )
    with Image.open(BytesIO(encoded)) as image:
        assert image.format == "JPEG"
        assert image.size == (5, 4)
    with pytest.raises(PreviewUnavailableError, match="byte"):
        extract_embedded_preview_bytes(
            path, max_pixels=20, max_bytes=100, reader=reader,
        )
    raw.postprocess.assert_not_called()
