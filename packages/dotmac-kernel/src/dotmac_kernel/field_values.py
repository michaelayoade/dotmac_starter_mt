"""One value read by its type, the same way for a form and for a file.

Nothing is guessed, rounded or filled in, and no message holds what was read.
A value comes back in one written form: dates as ``YYYY-MM-DD``, times as
``YYYY-MM-DDTHH:MM:SS``, numbers with a point and no separators, yes/no as
``true``/``false`` and a choice as its stored value. A blank stays blank.

Text is read as given: the caller decides what to trim. The order of day and
month and the decimal sign are said by the caller, never detected.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

DATE_ORDERS: Final = ("iso", "dmy", "mdy")
DECIMAL_SIGNS: Final = ("point", "comma")
VALUE_TYPES: Final = frozenset(
    {
        "text",
        "integer",
        "decimal",
        "money",
        "datetime",
        "date",
        "boolean",
        "choice",
        "reference",
    }
)
_MAX_DIGITS: Final = 30

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})", re.ASCII)
_ORDERED = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4})", re.ASCII)
_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?", re.ASCII)
_YES: Final = frozenset({"yes", "y", "true", "1"})
_NO: Final = frozenset({"no", "n", "false", "0"})


@dataclass(frozen=True, slots=True)
class Formats:
    """How dates and numbers are written. ``iso`` reads year-month-day only."""

    date_order: str = "iso"
    decimal_sign: str = "point"

    def __post_init__(self) -> None:
        if self.date_order not in DATE_ORDERS:
            raise ValueError("an unknown date order")
        if self.decimal_sign not in DECIMAL_SIGNS:
            raise ValueError("an unknown decimal sign")


class ValueRefused(ValueError):
    """The text is not certainly a value of the type."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _date(text: str, formats: Formats) -> date:
    found = _ISO.fullmatch(text)
    if found:
        year, month, day = (int(part) for part in found.groups())
    else:
        found = _ORDERED.fullmatch(text)
        if not found or formats.date_order == "iso":
            raise ValueRefused(
                "invalid_date",
                "not a date in the chosen form; a year is written with four digits",
            )
        first, second, year = int(found[1]), int(found[3]), int(found[4])
        day, month = (first, second) if formats.date_order == "dmy" else (second, first)
    try:
        return date(year, month, day)
    except ValueError:
        raise ValueRefused("invalid_date", "no such day in the calendar") from None


def _datetime(text: str, formats: Formats) -> str:
    day_text, separator, time_text = text.replace("T", " ", 1).partition(" ")
    day = _date(day_text, formats)
    hour = minute = second = 0
    if separator:
        found = _TIME.fullmatch(time_text)
        if not found:
            raise ValueRefused("invalid_time", "not a time as 14:05 or 14:05:00")
        hour, minute, second = int(found[1]), int(found[2]), int(found[3] or 0)
    return datetime(day.year, day.month, day.day, hour, minute, second).isoformat()


def _number(text: str, formats: Formats, decimals: int | None) -> str:
    point, group = (".", ",") if formats.decimal_sign == "point" else (",", ".")
    shape = (
        # A grouped number never begins with 0: "0,500" is a decimal written
        # with the other sign, and reading it as 500 would be a guess.
        rf"-?(\d+|[1-9]\d{{0,2}}(?:{re.escape(group)}\d{{3}})+)"
        rf"(?:{re.escape(point)}(\d+))?"
    )
    found = re.fullmatch(shape, text, flags=re.ASCII)
    if not found:
        raise ValueRefused(
            "invalid_number",
            "not a number in the chosen form; a minus stands in front, without "
            "brackets or a currency sign",
        )
    whole = found[1].replace(group, "")
    fraction = found[2] or ""
    if len(whole) + len(fraction) > _MAX_DIGITS:
        raise ValueRefused("invalid_number", "the number is too long")
    if decimals is not None and len(fraction) > decimals:
        raise ValueRefused(
            "too_many_decimals", f"at most {decimals} decimals; nothing is rounded"
        )
    sign = "-" if text.startswith("-") else ""
    whole = whole.lstrip("0") or "0"
    return f"{sign}{whole}.{fraction}" if fraction else f"{sign}{whole}"


def _choice(text: str, choices: Sequence[str], words: Sequence[tuple[str, str]]) -> str:
    if text in choices:
        return text
    wanted = text.casefold()
    found = {value for value in choices if value.casefold() == wanted}
    found |= {
        value for value, word in words if value in choices and word.casefold() == wanted
    }
    if len(found) != 1:
        raise ValueRefused("unknown_choice", "not one of the permitted choices")
    return found.pop()


def read_value(
    value_type: str,
    text: str,
    formats: Formats,
    *,
    required: bool = False,
    decimals: int | None = None,
    choices: Sequence[str] = (),
    choice_words: Sequence[tuple[str, str]] = (),
) -> str:
    """The one written form of `text`, or `ValueRefused`.

    `decimals` is the most a number may have. `choices` are the stored values of
    a choice, `choice_words` the words that may be written for them.
    """
    if value_type not in VALUE_TYPES:
        raise ValueError(f"unknown value type {value_type!r}")
    if not text:
        # A missing date is never today, and a missing amount is never zero.
        if required:
            raise ValueRefused("value_required", "a value is required")
        return ""
    if value_type == "date":
        return _date(text, formats).isoformat()
    if value_type == "datetime":
        return _datetime(text, formats)
    if value_type in ("decimal", "money"):
        return _number(text, formats, decimals)
    if value_type == "integer":
        return _number(text, formats, 0)
    if value_type == "boolean":
        word = text.casefold()
        if word in _YES:
            return "true"
        if word in _NO:
            return "false"
        raise ValueRefused("invalid_yes_no", "write yes or no")
    if value_type == "choice":
        return _choice(text, choices, choice_words)
    return text


__all__ = [
    "DATE_ORDERS",
    "DECIMAL_SIGNS",
    "VALUE_TYPES",
    "Formats",
    "ValueRefused",
    "read_value",
]
