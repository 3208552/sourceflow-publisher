from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

try:
    import jdatetime
except Exception:  # pragma: no cover
    jdatetime = None

_PERSIAN_DIGITS_TABLE = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def to_persian_digits(value: str) -> str:
    return (value or "").translate(_PERSIAN_DIGITS_TABLE)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_local(dt: datetime, tz_name: str) -> datetime:
    tz = ZoneInfo((tz_name or "Asia/Tehran").strip() or "Asia/Tehran")
    return _as_utc(dt).astimezone(tz)


def format_shamsi(dt: datetime, tz_name: str = "Asia/Tehran", include_seconds: bool = False) -> str:
    local_dt = _to_local(dt, tz_name)

    if jdatetime:
        jdt = jdatetime.datetime.fromgregorian(datetime=local_dt.replace(tzinfo=None))
        date_part = f"{jdt.year:04d}/{jdt.month:02d}/{jdt.day:02d}"
    else:
        date_part = local_dt.strftime("%Y/%m/%d")

    time_part = local_dt.strftime("%H:%M:%S" if include_seconds else "%H:%M")
    return to_persian_digits(f"{date_part} {time_part}")


def hours_to_label(hours: int) -> str:
    if hours <= 1:
        return "در لحظه"
    if hours == 3:
        return "۳ ساعت اخیر"
    if hours == 24:
        return "۲۴ ساعت اخیر"
    if hours == 72:
        return "۳ روز اخیر"
    if hours == 168:
        return "۱ هفته اخیر"
    if hours == 720:
        return "۱ ماه اخیر"
    return f"{to_persian_digits(str(hours))} ساعت اخیر"
