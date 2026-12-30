"""One way to write a phone number and an e-mail address.

Stored and compared in this form, whichever road the value came by.
"""

from __future__ import annotations

import re
from typing import Final

_EMAIL: Final = re.compile(r"[^@\s,;<>()]+@[^@\s,;<>()]+\.[^@\s,;<>()]+")
_PHONE: Final = re.compile(r"\+?[0-9 ().-]+")
_DIGITS: Final = range(7, 16)


def clean_email(value: str) -> str:
    """Trimmed and in small letters; `ValueError` for what is no address."""
    cleaned = value.strip().lower()
    if not _EMAIL.fullmatch(cleaned):
        raise ValueError("not an e-mail address")
    return cleaned


def clean_phone(value: str) -> str:
    """The digits, with the leading "+" if given; `ValueError` for what is no
    number. No country is guessed."""
    raw = value.strip()
    digits = "".join(c for c in raw if c.isascii() and c.isdigit())
    if not _PHONE.fullmatch(raw) or len(digits) not in _DIGITS:
        raise ValueError("not a phone number")
    return ("+" if raw.startswith("+") else "") + digits


def _place(text: str) -> str:
    parts = text.split(",")
    if len(parts) != 2:
        raise ValueError("a map point is latitude, longitude")
    latitude, longitude = (float(part.strip()) for part in parts)
    # also refuses "nan", which compares false
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError("outside the world")
    return f"{latitude:.6f},{longitude:.6f}"


def clean_point(value: str) -> str:
    return _place(value)


def clean_path(value: str) -> str:
    """Two or more points, one after another, separated by ``;``."""
    points = [p for p in value.split(";") if p.strip()]
    if not 2 <= len(points) <= 2000:
        raise ValueError("a line has from 2 to 2000 points")
    return ";".join(_place(point) for point in points)


CLEANERS: Final = {
    "email": clean_email,
    "phone": clean_phone,
    "point": clean_point,
    "path": clean_path,
}

__all__ = ["CLEANERS", "clean_email", "clean_phone"]
