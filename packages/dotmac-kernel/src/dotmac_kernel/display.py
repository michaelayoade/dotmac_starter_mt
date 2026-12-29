"""Per-request tenant display settings (timezone + date/datetime formats).

Mirrors dotmac_kernel.branding: resolved at most once per request, memoized on
`request.state.display`, warmed by `require_web_auth`. Templates consume it
ONLY via the `local_datetime`/`local_date` Jinja filters registered in
dotmac_kernel.templating (governance:
tests/architecture/test_web_conventions.py::test_timestamp_renders_go_through_local_filters).

The JSON API is deliberately untouched: responses remain ISO-8601 UTC.
Display formatting is a web-portal presentation concern; API consumers do
their own localization.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import sqlalchemy as sa
from fastapi import Request
from sqlalchemy.orm import Session

from dotmac_kernel.money import registered_currency
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    get_spec,
    register_specs,
    resolve_value,
)
from dotmac_kernel.transactions import conflict_savepoint

_UTC = ZoneInfo("UTC")


def _listed_or_empty(value: object) -> None:
    if value and registered_currency(str(value)) is None:
        raise ValueError(f"not a listed currency: {value!r}")


#: The company's own currency, beside its time zone. Empty: not said yet.
COMPANY_CURRENCY: SettingSpec[str] = SettingSpec(
    domain=SettingDomain.display,
    key="currency",
    value_type=SettingValueType.string,
    default="",
    label="Company currency",
    description="The currency the company keeps its books and prices in.",
    validator=_listed_or_empty,
)
register_specs([COMPANY_CURRENCY])


def _country_or_empty(value: object) -> None:
    said = str(value or "")
    if said and not (len(said) == 2 and said.isascii() and said.isalpha()):
        raise ValueError(f"not a two-letter country code: {value!r}")


#: The company's own country, for its documents and taxes. Empty: not said yet.
COMPANY_COUNTRY: SettingSpec[str] = SettingSpec(
    domain=SettingDomain.display,
    key="country",
    value_type=SettingValueType.string,
    default="",
    label="Company country",
    description="Two letters: where the company is, as its invoices say it.",
    validator=_country_or_empty,
)
register_specs([COMPANY_COUNTRY])


def company_country(db: Session, tenant_id: UUID) -> str:
    """The company's country code; empty: none is set."""
    held = resolve_value(
        db, SettingDomain.display, COMPANY_COUNTRY.key, tenant_id=tenant_id
    )
    return str(held or "").upper()


def company_currency(db: Session, tenant_id: UUID) -> str:
    """The company's currency code; empty: none is set."""
    held = resolve_value(
        db, SettingDomain.display, COMPANY_CURRENCY.key, tenant_id=tenant_id
    )
    return str(held or "").upper()


def company_day(db: Session, tenant_id: UUID, instant: datetime) -> date:
    """The day ``instant`` falls on for the company: in the time zone of its
    settings. Money is booked and periods are counted by this day, never by the
    UTC date."""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)  # SQLite returns naive UTC
    return instant.astimezone(load_display(db, tenant_id).timezone).date()


@dataclass(frozen=True)
class DisplaySettings:
    timezone: ZoneInfo
    date_format: str
    datetime_format: str


def default_display() -> DisplaySettings:
    """Spec-default display — used when there is no tenant or no warmed state."""
    return DisplaySettings(
        timezone=_UTC,
        date_format=str(get_spec(SettingDomain.display, "date_format").default),
        datetime_format=str(get_spec(SettingDomain.display, "datetime_format").default),
    )


def zone_named(name: str | None) -> ZoneInfo:
    """The time zone of that name, or UTC: a page never fails over a time zone."""
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return _UTC


DisplaySource = Callable[[Session, UUID], DisplaySettings]


def settings_display(db: Session, tenant_id: UUID) -> DisplaySettings:
    """The tenant's display settings, from the kernel's settings."""
    tz_name = resolve_value(db, SettingDomain.display, "timezone", tenant_id=tenant_id)
    return DisplaySettings(
        timezone=zone_named(str(tz_name)),
        date_format=str(
            resolve_value(db, SettingDomain.display, "date_format", tenant_id=tenant_id)
        ),
        datetime_format=str(
            resolve_value(
                db, SettingDomain.display, "datetime_format", tenant_id=tenant_id
            )
        ),
    )


_display_source: DisplaySource = settings_display


def install_display_source(source: DisplaySource) -> None:
    """An app that keeps its settings elsewhere says where the time zone and date
    formats come from, once, as it is composed. Installing the same function
    again does nothing; a second source is refused. The source reads inside a
    savepoint; it must let its errors out and never commit or roll back.

    A bridge for an app whose time zone and date formats are still its own
    values: it goes when the app's settings job moves them into the kernel's."""
    global _display_source
    if _display_source not in (settings_display, source):
        raise ValueError("display settings have one source, already installed")
    _display_source = source


def load_display(db: Session, tenant_id: UUID) -> DisplaySettings:
    """The display settings from the installed source; never a silent default."""
    if _display_source is settings_display:
        return settings_display(db, tenant_id)
    # The claimable savepoint: exports ask this inside a host's command.
    with conflict_savepoint(db):
        display = _display_source(db, tenant_id)
    if not isinstance(display, DisplaySettings):
        raise ValueError("the display source gave no display settings")
    return display


def said(value: object, shown: DisplaySettings) -> object:
    """A value as a person reads it: a moment in the company's zone and format,
    a day in its format, an amount grouped, with two decimals or as many more
    as it has (never rounded). Anything else as it is. For pages and messages;
    files, APIs and inputs keep the machine form."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)  # SQLite returns naive UTC
        return value.astimezone(shown.timezone).strftime(shown.datetime_format)
    if isinstance(value, date):
        return value.strftime(shown.date_format)
    if isinstance(value, Decimal) and value.is_finite():
        whole, _, part = f"{value:,f}".partition(".")
        return f"{whole}.{part.rstrip('0').ljust(2, '0')}"
    return value


def company_zone(db: Session, tenant_id: UUID) -> ZoneInfo:
    """The zone a person of this company types and reads times in."""
    return load_display(db, tenant_id).timezone


def moment_of(value: str, zone: ZoneInfo) -> datetime:
    """A typed date and time as a moment: with no offset said, it is the
    company's own time. `ValueError` when it is not one."""
    if len(value) <= 10:  # a day alone is not a moment
        raise ValueError("a date and a time")
    typed = datetime.fromisoformat(value)
    return typed if typed.tzinfo else typed.replace(tzinfo=zone)


def typed_moment(value: datetime, zone: ZoneInfo) -> str:
    """A moment as a form's date-and-time box holds it."""
    aware = value if value.tzinfo else value.replace(tzinfo=_UTC)
    return aware.astimezone(zone).strftime("%Y-%m-%dT%H:%M")


def get_request_display(request: Request, db: Session) -> DisplaySettings:
    cached = getattr(request.state, "display", None)
    if cached is not None:
        return cached
    tenant = getattr(request.state, "tenant", None)
    display = load_display(db, tenant.id) if tenant is not None else default_display()
    request.state.display = display
    return display


def falls_on(column: Any, day: date, leap: str) -> Any:
    """A yearly date in SQL: the same month and day; someone of 29 February has
    theirs, in other years, on the day ``leap`` ("feb28" or "mar1") says."""
    month, number = sa.extract("month", column), sa.extract("day", column)
    same = sa.and_(month == day.month, number == day.day)
    stands_in = (2, 28) if leap == "feb28" else (3, 1)
    if calendar.isleap(day.year) or (day.month, day.day) != stands_in:
        return same
    return sa.or_(same, sa.and_(month == 2, number == 29))


__all__ = [
    "DisplaySettings",
    "DisplaySource",
    "default_display",
    "falls_on",
    "get_request_display",
    "install_display_source",
    "load_display",
    "said",
    "settings_display",
    "zone_named",
]
