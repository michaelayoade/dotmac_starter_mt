"""Where somebody works, and how far from it they checked in or out.

Only the check itself is compared, when the person makes it: nothing follows
anybody between. Outside the distance is noted and told to their lead; it never
refuses a check and takes nothing from anybody."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from math import asin, cos, radians, sin, sqrt
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import WorkPlace
from dotmac_people.settings import ARRIVAL_DISTANCE

AWAY: Final = NoticeDeclaration(
    code="people.away_from_work_place",
    label="Checked in or out away from the work place",
    variables=("name", "day", "what"),
    audiences=("manager",),
    outside=(),
    sample={"name": "A. Person", "day": "3 March", "what": "600 m from Office"},
)


AWAY_TEXT: Final = MessageText(
    AWAY.code,
    "{name}: away from the work place",
    "{name} checked in or out away from the work place on {day}: {what}.",
)


def point(said: str | None) -> tuple[float, float] | None:
    """``"latitude,longitude"`` as a map field keeps it."""
    try:
        latitude, longitude = (float(part) for part in str(said or "").split(","))
    except ValueError:
        return None
    if not (abs(latitude) <= 90 and abs(longitude) <= 180):
        return None
    return latitude, longitude


def metres(a: tuple[float, float], b: tuple[float, float]) -> int:
    """Along the earth's surface."""
    north, east = radians(b[0] - a[0]), radians(b[1] - a[1])
    chord = (
        sin(north / 2) ** 2
        + cos(radians(a[0])) * cos(radians(b[0])) * sin(east / 2) ** 2
    )
    return round(2 * 6_371_000 * asin(sqrt(chord)))


def away(
    db: Session,
    employee: Employee,
    latitude: Decimal | None,
    longitude: Decimal | None,
    accuracy: str | None,
) -> tuple[int, str] | None:
    """How far outside, and from which place; ``None``: inside, or no way to
    say (no work place, no position or accuracy, or the company compares
    nothing). The position's own uncertainty is taken off first."""
    if employee.work_place_id is None or latitude is None or longitude is None:
        return None
    try:
        within = float(accuracy or "")
    except ValueError:
        return None
    if not 0 <= within < float("inf"):
        return None
    most = resolve(db, ARRIVAL_DISTANCE, tenant_id=employee.tenant_id)
    if not most:
        return None
    place = db.get(WorkPlace, employee.work_place_id)
    if place is None or place.tenant_id != employee.tenant_id or not place.active:
        return None
    there = point(place.position)
    if there is None:
        return None
    far = metres((float(latitude), float(longitude)), there)
    return (far, place.name) if far - within > most else None


def tell_lead(
    db: Session,
    employee: Employee,
    manager: UUID | None,
    found: tuple[int, str],
    which: str,
    now: datetime,
) -> None:
    if manager is None or manager == employee.party_id:
        return
    raise_notice(
        db,
        employee.tenant_id,
        AWAY.code,
        key=f"{AWAY.code}:{employee.id}:"
        f"{company_day(db, employee.tenant_id, now)}:{which}",
        values={
            "name": employee.employee_name,
            "day": f"{company_day(db, employee.tenant_id, now):%-d %B}",
            "what": f"{found[0]} m from {found[1]}",
        },
        audiences={"manager": [manager]},
        now=now,
    )


def _places(ctx: ListContext) -> list[tuple[str, str]]:
    from dotmac_people.staff_forms import _named

    return _named(WorkPlace)(ctx)


def _set(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    employee = ctx.db.get(Employee, UUID(str(record_id)), with_for_update=True)
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return
    said = str(values.get("at_place") or "")
    place = ctx.db.get(WorkPlace, UUID(said)) if said else None
    employee.work_place_id = (
        place.id if place is not None and place.tenant_id == ctx.tenant_id else None
    )
    ctx.db.flush()


ACTIONS: Final = (
    action(
        "set_work_place",
        T("people.action.set_work_place", "Set work place"),
        "people.employee.change",
        _set,
        ask=(
            ActionField(
                "at_place",
                T("people.field.at_place", "Work place (empty: none)"),
                "select",
                required=False,
                options=_places,
            ),
        ),
        bulk=True,
        confirm=T("people.action.set_work_place.effect", "Their work place is set."),
    ),
)
