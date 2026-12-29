"""The customer chooses the time of their visit from the times somebody is free
for. Off until the company switches it on."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import select, text

from dotmac_work_orders.field import crew
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import (
    CUSTOMERS_CHOOSE,
    CUSTOMERS_MOVE,
    MOVE_NOTICE_HOURS,
    OFFER_DAYS,
    OFFER_HOURS,
)


def _said(db: Any, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def customers_choose(db: Any, tenant_id: UUID) -> bool:
    return bool(_said(db, tenant_id, CUSTOMERS_CHOOSE))


def customers_move(db: Any, tenant_id: UUID) -> bool:
    return bool(_said(db, tenant_id, CUSTOMERS_MOVE))


def too_late_to_move(db: Any, visit: Any, now: datetime) -> bool:
    hours = int(_said(db, visit.tenant_id, MOVE_NOTICE_HOURS))
    start = visit.scheduled_start
    return start is None or start - now < timedelta(hours=hours)


def _kept(visit: Any) -> UUID | None:
    """A planned visit that moves keeps the person chosen for it."""
    if getattr(visit, "status", None) != "scheduled":
        return None
    return visit.installer_id


def _hours(said: object) -> list[int]:
    found = set()
    for word in str(said or "").split(","):
        if word.strip().isdigit() and int(word) < 24:
            found.add(int(word))
    return sorted(found)


#: A visit in one of these takes somebody's time, chosen or not.
_HELD: Final = ("scheduled", "dispatched", "in_progress", "paused")


def _lasting(minutes: int | None) -> timedelta:
    return timedelta(minutes=minutes or 60)


def _unassigned(db: Any, visit: Any) -> list[tuple[datetime, datetime]]:
    """The times of the planned visits nobody is chosen for yet."""
    rows = db.execute(
        select(
            WorkOrder.scheduled_start,
            WorkOrder.scheduled_end,
            WorkOrder.estimated_duration_minutes,
        ).where(
            WorkOrder.tenant_id == visit.tenant_id,
            WorkOrder.id != visit.id,
            WorkOrder.installer_id.is_(None),
            WorkOrder.status.in_(_HELD),
            WorkOrder.scheduled_start.is_not(None),
        )
    )
    return [(start, end or start + _lasting(minutes)) for start, end, minutes in rows]


def _room(
    said: Any,
    visit: Any,
    start: datetime,
    everybody: list[UUID],
    waiting: list[tuple[datetime, datetime]],
) -> bool:
    """Whether more people are free then than visits wait for one."""
    end = start + _lasting(visit.estimated_duration_minutes)
    probe = SimpleNamespace(
        id=visit.id,
        tenant_id=visit.tenant_id,
        skills=visit.skills,
        scheduled_start=start,
        scheduled_end=end,
        estimated_duration_minutes=visit.estimated_duration_minutes,
    )
    free = sum(1 for one in everybody if not said(probe, one))
    return free > sum(1 for s, e in waiting if s < end and e > start)


def _one_at_a_time(db: Any, tenant_id: UUID, start: datetime) -> None:
    """Held until the transaction ends: one choice per company and day."""
    day = company_day(db, tenant_id, start)
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"work_orders.times:{tenant_id}:{day.isoformat()}"},
    )


def take_time(db: Any, visit: Any, start: datetime) -> bool:
    """Whether the time can still be had, looked at again under the lock."""
    people = crew()
    if people is None:
        return False
    _one_at_a_time(db, visit.tenant_id, start)
    kept = _kept(visit)
    everybody = [kept] if kept else [p for p, _ in people.people(db, visit.tenant_id)]
    end = start + _lasting(visit.estimated_duration_minutes)
    said = people.loaded(db, visit, everybody, start, end)
    waiting = [] if kept else _unassigned(db, visit)
    return _room(said, visit, start, everybody, waiting)


def open_times(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Start times from tomorrow for which somebody who can be sent has nothing
    against. No name is shown: who goes is chosen afterwards."""
    db = ctx.db
    visit = db.get(WorkOrder, record_id)
    people = crew()
    if visit is None or visit.tenant_id != ctx.tenant_id or people is None:
        return []
    allowed = (
        customers_move
        if getattr(visit, "status", None) == "scheduled"
        else customers_choose
    )
    if not allowed(db, ctx.tenant_id):
        return []
    zone = company_zone(db, ctx.tenant_id)
    first = company_day(db, ctx.tenant_id, ctx.now) + timedelta(days=1)
    days = int(_said(db, ctx.tenant_id, OFFER_DAYS) or 0)
    hours = _hours(_said(db, ctx.tenant_id, OFFER_HOURS))
    kept = _kept(visit)
    everybody = [kept] if kept else [p for p, _name in people.people(db, ctx.tenant_id)]
    waiting = [] if kept else _unassigned(db, visit)
    starts = [
        datetime.combine(first + timedelta(days=n), time(hour), zone)
        for n in range(days)
        for hour in hours
    ]
    if not starts:
        return []
    last = starts[-1] + _lasting(visit.estimated_duration_minutes)
    said = people.loaded(db, visit, everybody, starts[0], last)
    return [
        Suggestion(start.isoformat(), start.strftime("%a %d %b, %H:%M"))
        for start in starts
        if _room(said, visit, start, everybody, waiting)
    ]


__all__ = [
    "customers_choose",
    "customers_move",
    "open_times",
    "take_time",
    "too_late_to_move",
]
