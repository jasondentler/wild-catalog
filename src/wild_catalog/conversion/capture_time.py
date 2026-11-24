"""Parse EXIF capture time without inventing offsets or precision."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass(frozen=True, slots=True)
class CaptureTime:
    value: datetime
    fractional_digits: int
    offset_known: bool


def parse_capture_time(
    date: str | None, subseconds: str | None = None, offset: str | None = None,
) -> CaptureTime | None:
    if not date:
        return None
    try:
        value = datetime.strptime(date.strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    digits = (subseconds or "").strip()
    precision = 0
    if re.fullmatch(r"[0-9]+", digits):
        precision = min(len(digits), 6)
        value = value.replace(microsecond=int(digits[:6].ljust(6, "0")))
    offset_known = False
    match = re.fullmatch(r"([+-])([0-9]{2}):([0-9]{2})", (offset or "").strip())
    if match:
        hours, minutes = int(match[2]), int(match[3])
        if hours < 24 and minutes < 60:
            delta = timedelta(hours=hours, minutes=minutes)
            value = value.replace(tzinfo=timezone(delta if match[1] == "+" else -delta))
            offset_known = True
    return CaptureTime(value, precision, offset_known)
