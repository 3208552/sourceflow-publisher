from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import jdatetime


PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
JALALI_MONTHS_FA = {
    1: "فروردین",
    2: "اردیبهشت",
    3: "خرداد",
    4: "تیر",
    5: "مرداد",
    6: "شهریور",
    7: "مهر",
    8: "آبان",
    9: "آذر",
    10: "دی",
    11: "بهمن",
    12: "اسفند",
}
GREGORIAN_MONTHS_FA = {
    1: "ژانویه",
    2: "فوریه",
    3: "مارس",
    4: "آوریل",
    5: "مه",
    6: "ژوئن",
    7: "ژوئیه",
    8: "اوت",
    9: "سپتامبر",
    10: "اکتبر",
    11: "نوامبر",
    12: "دسامبر",
}


def to_iran_time(value: datetime, timezone: str = "Asia/Tehran") -> datetime:
    zone = ZoneInfo(timezone)
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo("UTC"))
    return value.astimezone(zone)


def to_persian_digits(value: str) -> str:
    return (value or "").translate(PERSIAN_DIGITS)


def format_jalali_date(value: datetime, timezone: str = "Asia/Tehran") -> str:
    iran_time = to_iran_time(value, timezone)
    jalali_value = jdatetime.datetime.fromgregorian(datetime=iran_time)
    return to_persian_digits(jalali_value.strftime("%Y/%m/%d"))


def format_jalali_time(value: datetime, timezone: str = "Asia/Tehran") -> str:
    iran_time = to_iran_time(value, timezone)
    return f"ساعت {to_persian_digits(iran_time.strftime('%H:%M'))}"


def format_jalali_block(value: datetime, timezone: str = "Asia/Tehran") -> str:
    return f"{format_jalali_date(value, timezone)}\n{format_jalali_time(value, timezone)}"


def format_jalali_persian_datetime(value: datetime, timezone: str = "Asia/Tehran") -> str:
    iran_time = to_iran_time(value, timezone)
    jalali_value = jdatetime.datetime.fromgregorian(datetime=iran_time)
    day = to_persian_digits(str(jalali_value.day))
    month_name = JALALI_MONTHS_FA.get(jalali_value.month, "")
    year = to_persian_digits(str(jalali_value.year))
    return f"{day} {month_name} {year}، {format_jalali_time(value, timezone)}"


def format_gregorian_persian_date(value: datetime, timezone: str = "Asia/Tehran") -> str:
    iran_time = to_iran_time(value, timezone)
    month_name = GREGORIAN_MONTHS_FA.get(iran_time.month, "")
    return to_persian_digits(f"{iran_time.day} {month_name} {iran_time.year}")
