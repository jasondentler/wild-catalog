from datetime import datetime, timedelta
from io import BytesIO

from wild_catalog.conversion import exif


def test_precise_capture_metadata_does_not_change_legacy_timestamp(monkeypatch):
    tags = {
        "EXIF DateTimeOriginal": "2026:04:02 17:34:08",
        "EXIF SubSecTimeOriginal": "123",
        "EXIF OffsetTimeOriginal": "-06:00",
        "EXIF SubSecTime": "999",
    }
    monkeypatch.setattr(exif.exifread, "process_file", lambda *args, **kwargs: tags)
    result = exif.extract_metadata(BytesIO(b"raw"))
    assert result.captured_at == datetime(2026, 4, 2, 17, 34, 8)
    assert result.capture_time.value.microsecond == 123000
    assert result.capture_time.value.utcoffset() == timedelta(hours=-6)
    assert result.capture_time.fractional_digits == 3


def test_original_date_does_not_borrow_modification_time_precision(monkeypatch):
    tags = {
        "EXIF DateTimeOriginal": "2026:04:02 17:34:08",
        "EXIF SubSecTime": "999",
        "EXIF OffsetTime": "+03:00",
    }
    monkeypatch.setattr(exif.exifread, "process_file", lambda *args, **kwargs: tags)
    result = exif.extract_metadata(BytesIO(b"raw"))
    assert result.capture_time.fractional_digits == 0
    assert result.capture_time.value.tzinfo is None


def test_generic_timestamp_precision(monkeypatch):
    tags = {
        "Image DateTime": "2026:04:02 17:34:08",
        "EXIF SubSecTime": "45",
        "EXIF OffsetTime": "+03:00",
    }
    monkeypatch.setattr(exif.exifread, "process_file", lambda *args, **kwargs: tags)
    result = exif.extract_metadata(BytesIO(b"raw"))
    assert result.capture_time.value.microsecond == 450000
    assert result.capture_time.value.utcoffset() == timedelta(hours=3)
