"""Typed variables: what a declared type accepts and how it is written out.

A render context may give a variable a type. The caller then passes a Python
value of that type and this module writes it as text, using the tenant's format
settings. A value of another type is refused, so a number or a date can never be
formatted differently by each caller. An untyped variable is text, as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_template_studio.rendering import RenderRefusedError

VARIABLE_TYPES = ("text", "integer", "decimal", "date", "datetime")


@dataclass(frozen=True, slots=True)
class ValueFormats:
    """How typed values are written.

    Date, time and zone are the organisation's `display` settings; the defaults
    here apply where the assembly declares none.
    """

    date_format: str = "%Y-%m-%d"
    datetime_format: str = "%Y-%m-%d %H:%M"
    timezone: str = "UTC"
    group_thousands: bool = True


def _write(name: str, kind: str, value: Any, formats: ValueFormats) -> str:
    refused = RenderRefusedError(f"value for {name!r} is not of type {kind}")
    if kind == "text":
        if isinstance(value, str):
            return value
        raise refused
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise refused
        return format(value, ",d" if formats.group_thousands else "d")
    if kind == "decimal":
        if isinstance(value, bool) or not isinstance(value, int | Decimal):
            raise refused
        number = Decimal(value)
        if not number.is_finite():
            raise refused
        return format(number, ",f" if formats.group_thousands else "f")
    if kind == "date":
        if isinstance(value, datetime) or not isinstance(value, date):
            raise refused
        return value.strftime(formats.date_format)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise refused
    try:
        zone = ZoneInfo(formats.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RenderRefusedError("the timezone setting is not a known zone") from exc
    return value.astimezone(zone).strftime(formats.datetime_format)


def _kind_of(value: Any) -> str | None:
    """A day, moment or amount given as itself is written the company's way,
    declared or not: no module formats its own."""
    if isinstance(value, datetime):
        return "datetime"
    if isinstance(value, date):
        return "date"
    return "decimal" if isinstance(value, Decimal) else None


def format_values(
    values: Mapping[str, Any],
    types: Mapping[str, str],
    lists: Mapping[str, Any],
    formats: ValueFormats,
) -> dict[str, Any]:
    """`values` with every typed scalar and list item written as text.

    Absent and `None` values are left as they are: the renderer already decides
    what a missing value means.
    """

    def written(name: str, value: Any) -> Any:
        kind = types.get(name) or _kind_of(value)
        if kind is None or value is None:
            return value
        return _write(name, kind, value, formats)

    result: dict[str, Any] = {}
    for name, value in values.items():
        if name in lists and isinstance(value, list | tuple):
            result[name] = [
                {key: written(key, item) for key, item in row.items()}
                if isinstance(row, Mapping)
                else row
                for row in value
            ]
        else:
            result[name] = written(name, value)
    return result


__all__ = ["VARIABLE_TYPES", "ValueFormats", "format_values"]
