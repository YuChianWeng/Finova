"""Asia/Taipei date and time helpers.

Every timestamp the API returns is normalised to ``+08:00``.  The ledger stores
v1 ``timestamp`` strings verbatim, so the normaliser accepts the shapes that
exist in the data (``T`` or space separator, optional fraction, ``Z`` or
``+0800``) and fails loudly on anything else instead of emitting an invalid
contract value.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")


class DateFormatError(ValueError):
    """A date/time value does not match the contract's ISO shape."""


def now_taipei() -> datetime:
    return datetime.now(tz=TAIPEI)


def parse_iso_date(text: str, *, field: str = "date") -> date:
    if not isinstance(text, str):
        raise DateFormatError(f"{field} 必須是 YYYY-MM-DD")
    match = _DATE_RE.match(text.strip())
    if not match:
        raise DateFormatError(f"{field} 必須是 YYYY-MM-DD")
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError as exc:
        raise DateFormatError(f"{field} 不是有效日期") from exc


def parse_iso_month(text: str, *, field: str = "month") -> tuple[int, int]:
    if not isinstance(text, str):
        raise DateFormatError(f"{field} 必須是 YYYY-MM")
    match = _MONTH_RE.match(text.strip())
    if not match:
        raise DateFormatError(f"{field} 必須是 YYYY-MM")
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise DateFormatError(f"{field} 不是有效月份")
    return year, month


def month_start(year: int, month: int) -> date:
    return date(year, month, 1)


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def iso_week_label(value: date) -> str:
    year, week, _ = value.isocalendar()
    return f"{year}-W{week:02d}"


def parse_iso_week(text: str, *, field: str = "week") -> date:
    """The Monday of an ISO week written as ``YYYY-Www``.

    ``date.fromisocalendar`` rejects weeks that do not exist in that ISO year
    (for example ``2025-W53``), so a label can never silently slide into the
    next year's week 1.
    """

    if not isinstance(text, str):
        raise DateFormatError(f"{field} 必須是 YYYY-Www")
    match = _WEEK_RE.match(text.strip())
    if not match:
        raise DateFormatError(f"{field} 必須是 YYYY-Www")
    year, week = int(match.group(1)), int(match.group(2))
    try:
        monday = date.fromisocalendar(year, week, 1)
    except ValueError as exc:
        raise DateFormatError(f"{field} 不是有效週次") from exc
    iso_year, iso_week, _ = monday.isocalendar()
    if (iso_year, iso_week) != (year, week):  # pragma: no cover - fromisocalendar is strict
        raise DateFormatError(f"{field} 不是有效週次")
    return monday


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def normalize_datetime(value: str | None, *, fallback: str | None = None) -> str:
    """Return an ``ISODateTime`` with a literal ``+08:00`` suffix."""

    if value is None or str(value).strip() == "":
        if fallback is None:
            raise DateFormatError("timestamp 不可為空")
        value = fallback
    text = str(value).strip()
    if len(text) == 10 and _DATE_RE.match(text):
        text = text + "T00:00:00"
    # ``datetime.fromisoformat`` accepts both ``T`` and a space separator and
    # handles ``Z`` since Python 3.11.
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        # Never echo the stored value: timestamps can be private row content,
        # and exception text may reach a log sink.
        raise DateFormatError("無法解析時間格式") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TAIPEI)
    parsed = parsed.astimezone(TAIPEI)
    if parsed.microsecond:
        return parsed.strftime("%Y-%m-%dT%H:%M:%S.%f") + "+08:00"
    return parsed.strftime("%Y-%m-%dT%H:%M:%S") + "+08:00"


def normalize_date(value: str | None, *, fallback: str | None = None) -> str:
    if value is None or str(value).strip() == "":
        if fallback is None:
            raise DateFormatError("date 不可為空")
        value = fallback
    text = str(value).strip()
    if len(text) >= 10 and _DATE_RE.match(text[:10]):
        return text[:10]
    return normalize_datetime(text)[:10]


def combine_snapshot(snapshot_date: str, snapshot_time: str) -> str:
    date_text = str(snapshot_date).strip()
    time_text = str(snapshot_time).strip()
    if "T" in time_text:
        return normalize_datetime(time_text)
    return normalize_datetime(f"{date_text}T{time_text}")


def day_end_iso(value: date) -> str:
    return f"{value.isoformat()}T23:59:59+08:00"


def date_start_iso(value: date) -> str:
    return f"{value.isoformat()}T00:00:00+08:00"


def instant_key(value: str | None) -> str | None:
    """Fixed-width UTC instant key, exact to the microsecond.

    Stored timestamps are v1 strings that may be written as ``T`` or space
    separated, with or without fractional seconds, with ``Z``, ``+0800`` or
    ``+08:00``.  Comparing them as raw text is wrong at the same instant
    (``...12:00:00.000000+08:00`` sorts after ``...12:00:00+08:00``) and for
    mixed offsets.  This key normalises every accepted shape to
    ``YYYY-MM-DDTHH:MM:SS.ffffff`` in UTC, so lexicographic order equals
    chronological order and no float/JDN conversion is involved.

    ``None`` means the value cannot be interpreted; SQL comparisons against it
    are NULL and therefore exclude the row (fail closed) instead of ordering it
    by accident.
    """

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 10 and _DATE_RE.match(text):
        text = text + "T00:00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TAIPEI)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")
