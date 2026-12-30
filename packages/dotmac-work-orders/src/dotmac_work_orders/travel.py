"""Travel between one technician's visits of a day, reckoned from the places
kept: a fixed time, or the straight line at a set speed. No map service is asked
and nobody's position is read."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from math import asin, ceil, cos, radians, sin, sqrt
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.display import settings_display
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_work_orders.field import place_point
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import TRAVEL, TRAVEL_MINUTES, TRAVEL_SPEED

_EARTH_KM = 6371.0
#: A visit that stands in the day; a draft or called-off one is not travelled to.
IN_THE_DAY = (
    "scheduled",
    "dispatched",
    "in_progress",
    "paused",
    "completed",
    "approved",
)
UNKNOWN = "Not known"


def reckoned(db: Session, tenant_id: UUID) -> str:
    """``off``, ``fixed`` or ``distance``, as the company chose."""
    return str(resolve_value(db, TRAVEL.domain, TRAVEL.key, tenant_id=tenant_id))


def _number(db: Session, tenant_id: UUID, spec: Any) -> int:
    return int(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id))


def kilometres(first: tuple[float, float], second: tuple[float, float]) -> float:
    """The straight line between two points given as latitude, longitude."""
    lat_a, lon_a, lat_b, lon_b = map(radians, (*first, *second))
    part = (
        sin((lat_b - lat_a) / 2) ** 2
        + cos(lat_a) * cos(lat_b) * sin((lon_b - lon_a) / 2) ** 2
    )
    return 2 * _EARTH_KM * asin(sqrt(min(1.0, part)))


def between(db: Session, first: WorkOrder, second: WorkOrder) -> str:
    """What is said of the way from ``first`` to ``second``. Never a guess: a
    place that is not known, or not the one the visit names, is said so."""
    how = reckoned(db, second.tenant_id)
    if how == "off":
        return ""
    if how == "fixed":
        return f"{_number(db, second.tenant_id, TRAVEL_MINUTES)} min"
    start, end = place_point(db, first), place_point(db, second)
    if start is None or end is None:
        return UNKNOWN
    speed = _number(db, second.tenant_id, TRAVEL_SPEED)
    return f"{ceil(kilometres(start, end) / speed * 60)} min"


def day_key(row: WorkOrder) -> tuple[str, datetime, str]:
    """The order of a day: the places given by hand, then the planned time,
    then the visit's number where two are planned at the same minute."""
    assert row.scheduled_start is not None
    start = row.scheduled_start
    start = start if start.tzinfo else start.replace(tzinfo=UTC)
    return (row.day_order or "~", start, row.public_id)


def _day_of(row: WorkOrder, zone: ZoneInfo) -> datetime:
    return (
        day_key(row)[1]
        .astimezone(zone)
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )


def travel_before(
    db: Any, scope: Any, ids: Sequence[UUID], viewer: Any
) -> dict[UUID, str]:
    """For each visit, the way to it from the same technician's visit before it
    that day; nothing on the first one."""
    how = reckoned(db, scope.tenant_id)
    if how == "off":
        return {}
    zone = settings_display(db, scope.tenant_id).timezone
    asked = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(list(ids)),
            WorkOrder.installer_id.is_not(None),
            WorkOrder.scheduled_start.is_not(None),
            WorkOrder.status.in_(IN_THE_DAY),
        )
    ).all()
    days: dict[tuple[UUID, datetime], list[WorkOrder]] = {}
    out = {}
    for row in asked:
        first = _day_of(row, zone)
        key = (row.installer_id, first)
        if key not in days:
            days[key] = sorted(
                db.scalars(
                    select(WorkOrder).where(
                        WorkOrder.tenant_id == scope.tenant_id,
                        WorkOrder.installer_id == row.installer_id,
                        WorkOrder.status.in_(IN_THE_DAY),
                        WorkOrder.scheduled_start >= first.astimezone(UTC),
                        WorkOrder.scheduled_start
                        < (first + timedelta(days=1)).astimezone(UTC),
                    )
                ),
                key=day_key,
            )
        earlier = [one for one in days[key] if day_key(one) < day_key(row)]
        if earlier:
            out[row.id] = between(db, earlier[-1], row)
    return out
