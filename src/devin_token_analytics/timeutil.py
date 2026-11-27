"""Time parsing and formatting helpers for Devin token analytics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

UTC = timezone.utc
_FRACTION_RE = re.compile(r"(\.\d{6})\d+")


def local_tz():
    """Return the host's current local timezone."""
    return datetime.now().astimezone().tzinfo or UTC


def parse_iso_utc(value: str | None) -> datetime | None:
    """Parse ISO timestamps, including nanosecond UTC strings ending in Z."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    # Python accepts microseconds, while Devin sometimes writes nanoseconds.
    text = _FRACTION_RE.sub(r"\1", text)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iso_local(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(local_tz()).isoformat(timespec="seconds")


def epoch_to_utc(epoch: int | float) -> datetime:
    return datetime.fromtimestamp(epoch, UTC)


def epoch_to_local(epoch: int | float) -> datetime:
    return datetime.fromtimestamp(epoch, local_tz())


def utc_epoch(dt: datetime) -> int:
    return int(dt.astimezone(UTC).timestamp())


def local_day_start_epoch(day) -> int:
    tz = local_tz()
    return int(datetime.combine(day, datetime.min.time(), tzinfo=tz).astimezone(UTC).timestamp())


def format_local_from_epoch(epoch: int | float | None) -> str | None:
    if epoch is None:
        return None
    return epoch_to_local(epoch).isoformat(timespec="seconds")


def floor_epoch(epoch: int | float, width_seconds: int) -> int:
    return int(epoch // width_seconds) * width_seconds


def add_months(day, months: int):
    """Add months to a date-like object without external dependencies."""
    month_index = day.year * 12 + (day.month - 1) + months
    year, month0 = divmod(month_index, 12)
    month = month0 + 1
    return day.replace(year=year, month=month, day=1)


def month_start(day):
    return day.replace(day=1)


def week_start(day):
    return day - timedelta(days=day.weekday())
