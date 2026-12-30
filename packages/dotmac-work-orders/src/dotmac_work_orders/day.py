"""A technician's day: the order of their visits, set by hand, and when they
arrived and left, each press kept as its own fact. Off until the company
switches it on. Nothing follows anybody: no position is read here."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from dotmac_kernel.commands import Locked
from dotmac_kernel.display import settings_display
from dotmac_kernel.doctype_resource import MapPlace, OwnDetail, OwnTable
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.settings import INSTALLERS_SHOW_PHOTOS, TECHNICIAN_DAY
from dotmac_work_orders.travel import IN_THE_DAY, between, reckoned

_OFF = "The technician's day is switched off."
_STANDING = ("scheduled", "dispatched", "in_progress", "paused")


def _on(db: Session, tenant_id: UUID) -> bool:
    spec = TECHNICIAN_DAY
    return bool(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id))


def day_blocked(locked: Locked, row: WorkOrder) -> str | None:
    db = object_session(row)
    assert db is not None
    return None if _on(db, row.tenant_id) else _OFF


def order_blocked(locked: Locked, row: WorkOrder) -> str | None:
    if said := day_blocked(locked, row):
        return said
    if row.installer_id is None or row.scheduled_start is None:
        return "It has no installer or no time yet."
    return None


def my_day(ctx: ListContext, accounts: Any) -> OwnDetail:
    """The signed-in installer's visits of today, in their order; one nobody
    ordered says so and comes after, by its time."""
    db = ctx.db
    if not _on(db, ctx.tenant_id):
        return OwnDetail()
    zone = _zone(db, ctx.tenant_id)
    first = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    visits = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == ctx.tenant_id,
            WorkOrder.installer_id == ctx.actor.id,
            # the statuses the travel column counts, or the two differ
            WorkOrder.status.in_(IN_THE_DAY),
            WorkOrder.scheduled_start >= first.astimezone(UTC),
            WorkOrder.scheduled_start < (first + timedelta(days=1)).astimezone(UTC),
        )
    ).all()
    if not visits:
        return OwnDetail()
    ordered = sorted(
        visits,
        key=lambda v: (v.day_order or "~", _utc(v.scheduled_start), v.public_id),
    )
    # a column only where the company reckons travel
    travel = reckoned(db, ctx.tenant_id) != "off"
    ways = ["", *(between(db, a, b) for a, b in pairwise(ordered))] if travel else []
    return OwnDetail(
        tables=(
            OwnTable(
                "My day",
                (
                    "Order",
                    "Time",
                    "Address",
                    "Visit",
                    "Status",
                    *(("Travel to it",) if travel else ()),
                ),
                tuple(
                    (
                        v.day_order[-2:] if v.day_order else "not ordered yet",
                        f"{_utc(v.scheduled_start).astimezone(zone):%H:%M}",
                        MapPlace(v.address) if v.address else "",
                        v.public_id,
                        v.status.replace("_", " ").capitalize(),
                        *((ways[at],) if travel else ()),
                    )
                    for at, v in enumerate(ordered)
                ),
            ),
        )
    )


def visit_route(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """Beside the installer's visit: its address, which opens the phone's map,
    and today's visits in their order where the company keeps a day."""
    row = ctx.db.get(WorkOrder, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return OwnDetail()
    address = (("Open in the map", MapPlace(row.address)),) if row.address else ()
    return OwnDetail(figures=address, tables=my_day(ctx, None).tables)


def installers_show(ctx: ListContext) -> frozenset[str]:
    """Whom installers may show their own photos to: nobody until the company
    switches it on."""
    spec = INSTALLERS_SHOW_PHOTOS
    on = resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id)
    return frozenset({CUSTOMER}) if on else frozenset()


def _zone(db: Session, tenant_id: UUID) -> ZoneInfo:
    return settings_display(db, tenant_id).timezone


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def same_day(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    """The installer's other visits of that day: locked with this one."""
    row = db.get(WorkOrder, record_id)
    if row is None or row.installer_id is None or row.scheduled_start is None:
        return {}
    first = (
        _utc(row.scheduled_start)
        .astimezone(_zone(db, tenant_id))
        .replace(hour=0, minute=0, second=0, microsecond=0)
    )
    return {
        WorkOrder: db.scalars(
            select(WorkOrder.id).where(
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.installer_id == row.installer_id,
                WorkOrder.status.in_(_STANDING),
                WorkOrder.scheduled_start >= first.astimezone(UTC),
                WorkOrder.scheduled_start < (first + timedelta(days=1)).astimezone(UTC),
                WorkOrder.id != record_id,
            )
        ).all()
    }


def earlier(row: WorkOrder, others: Iterable[WorkOrder], day: str) -> None:
    """One place up, and the whole day numbered as it then stands. Visits nobody
    ordered come after the ordered ones, by their time."""
    visits = sorted(
        {v.id: v for v in (row, *others)}.values(),
        key=lambda v: (v.day_order or "~", _utc(v.scheduled_start), v.public_id),
    )
    at = next(i for i, v in enumerate(visits) if v.id == row.id)
    if at:
        visits[at - 1], visits[at] = visits[at], visits[at - 1]
    for number, visit in enumerate(visits, 1):
        visit.day_order = f"{day} {number:02d}"


def do_earlier(locked: Locked, row: WorkOrder, value: Any, now: datetime) -> list[Any]:
    db = object_session(row)
    assert db is not None and row.scheduled_start is not None
    zone = _zone(db, row.tenant_id)
    day = _utc(row.scheduled_start).astimezone(zone).date().isoformat()
    earlier(row, locked.all(WorkOrder), day)
    return []


def pressed(locked: Locked, row: WorkOrder, what: str, now: datetime) -> list[Any]:
    """The press as its own fact. A wrong one is corrected by a new press."""
    try:
        person = UUID(locked.actor_id)
    except ValueError:
        raise ConflictError("A person presses this themselves.") from None
    db = object_session(row)
    assert db is not None
    db.add(
        WorkOrderEvent(
            id=uuid4(),
            tenant_id=row.tenant_id,
            work_order_id=row.id,
            actor_id=person,
            event=what,
            previous_status=row.status,
            new_status=row.status,
            occurred_at=now,
            received_at=now,
            client_event_id=uuid4(),
        )
    )
    return []


def left(locked: Locked, row: WorkOrder, value: Any, now: datetime) -> list[Any]:
    row.left_at = now
    return pressed(locked, row, "left", now)
