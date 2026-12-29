"""Whose birthday or work anniversary is near: the tab on the staff list and its
column. A day and a month, never a year or an age. Somebody who switched off that
colleagues hear their dates is not among them."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.display import company_day, falls_on

from dotmac_people.contracts import Standing
from dotmac_people.models import Employee

#: Who sees the column that says which day it is.
READ = "people.dates.read"
#: When a yearly date of 29 February comes in other years.
LEAP = "feb28"
_AHEAD = 30


#: Whose birthday is near, from whoever keeps birthdays.
BIRTHDAYS: Final = "people.birthdays"


@dataclass(frozen=True, slots=True)
class Birthdays:
    code: str
    #: ``(tenant_id, days, leap=, living=)`` -> a query of the persons whose
    #: birthday falls on one of the days.
    on: Callable[..., Any]
    #: ``(db, person_ids)`` -> person id to ``(month, day)``, never the year.
    of: Callable[..., Mapping[Any, tuple[int, int]]]


def birthdays() -> Birthdays | None:
    """None where nobody keeps them: no birthdays are then shown or told."""
    try:
        found = active_contributions(BIRTHDAYS)
    except ContributionError:  # nothing composed: the filter is only checked
        return None
    return next((one for one in found if isinstance(one, Birthdays)), None)


def _near(today: date, days: int) -> Any:
    spread = [today + timedelta(days=n) for n in range(days + 1)]
    ways = [
        sa.and_(
            falls_on(Employee.date_of_joining, day, LEAP),
            Employee.date_of_joining < day.replace(day=1, month=1),
        )
        for day in spread
    ]
    if kept := birthdays():
        born = kept.on(Employee.tenant_id, spread, leap=LEAP)
        ways.append(Employee.party_id.in_(born))
    return sa.and_(
        sa.or_(*ways),
        # not the status: no list reads it, and excluding who has notice told it
        Employee.standing != Standing.HAS_LEFT,
        Employee.dates_quiet.is_(False),
    )


_DAYS: Final = {"week": 7, "month": _AHEAD}


def _asked(scope: Any, value: str) -> Any:
    """The staff whose day is near. Birth dates are another owner's, so this
    answers the keys and the list declares none of their columns."""
    days = _DAYS.get(value)
    if days is None:
        raise ValueError(value)
    return (
        sa.select(Employee.id)
        .where(Employee.tenant_id == scope.tenant_id, _near(date.today(), days))
        .correlate(None)
    )


#: Asking by it says whose day is near, so it takes the column's right.
FILTER = among("coming_up", _asked, permission=READ, choices=tuple(_DAYS))


def _next(month: int, of_day: int, today: date) -> date | None:
    for n in range(_AHEAD + 1):
        day = today + timedelta(days=n)
        if (day.month, day.day) == (month, of_day):
            return day
        leap_day = month == 2 and of_day == 29 and (day.month, day.day) == (2, 28)
        if leap_day and (day + timedelta(days=1)).month == 3:
            return day
    return None


def _said(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    if not viewer.holds(READ):
        return {}
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    rows = db.execute(
        sa.select(
            Employee.id,
            Employee.party_id,
            Employee.date_of_joining,
            Employee.standing,
            Employee.dates_quiet,
        ).where(Employee.id.in_(ids))
    ).all()
    kept = birthdays()
    born = kept.of(db, [row.party_id for row in rows]) if kept else {}
    said = {}
    for row in rows:
        if row.dates_quiet or row.standing == Standing.HAS_LEFT:
            continue
        parts = []
        birth = born.get(row.party_id)
        if birth and (day := _next(*birth, today)):
            parts.append(f"Birthday {day:%-d %B}")
        day = _next(row.date_of_joining.month, row.date_of_joining.day, today)
        if day and day.year > row.date_of_joining.year:
            parts.append(f"Work anniversary {day:%-d %B}")
        said[row.id] = ", ".join(parts)
    return said


COLUMN = computed("coming_up_day", "Coming up", _said)

__all__ = [
    "BIRTHDAYS",
    "COLUMN",
    "FILTER",
    "LEAP",
    "READ",
    "Birthdays",
    "birthdays",
]
