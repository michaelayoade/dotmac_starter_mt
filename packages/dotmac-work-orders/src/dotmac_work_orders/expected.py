"""``services.expected``: what a customer is told about the visit a service waits
for. Until a time is offered or agreed they see no visit, only this."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_zone
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import and_, exists, or_, select

from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import ANSWERED, WAITING
from dotmac_work_orders.settings import SERVICE_STARTS

_PLANNED = ("scheduled", "dispatched", "in_progress", "paused")


def _words(db: Any, tenant_id: UUID, visit: WorkOrder) -> str:
    if visit.status == "offered":
        return "Choose a time for your visit"
    if visit.status in _PLANNED and visit.scheduled_start is not None:
        when = visit.scheduled_start.astimezone(company_zone(db, tenant_id))
        return f"Visit planned for {when:%a %d %b, %H:%M}"
    return "We're planning your visit"


def expected(
    db: Any, tenant_id: UUID, refs: Mapping[UUID, list[str]]
) -> dict[UUID, str]:
    named = {ref: service for service, found in refs.items() for ref in found}
    if not named:
        return {}
    rows = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.status.in_(("draft", "offered", *_PLANNED)),
            or_(
                WorkOrder.service_id.in_(list(refs)),
                WorkOrder.service_ref.in_(list(named)),
            ),
        )
    )
    found: dict[UUID, str] = {}
    for visit in rows:
        service = visit.service_id if visit.service_id in refs else None
        service = service or named.get(visit.service_ref or "")
        if service is not None:
            found[service] = _words(db, tenant_id, visit)
    return found


__all__ = ["expected", "waited", "waiting"]


def waiting(
    db: Any, tenant_id: UUID, refs: list[str], of_line: Any = None
) -> list[str]:
    """``services.expected_work``: the visits still to come for a service, by
    name, for staff. A finished installation that waits for its check counts
    where only a checked one starts the service."""
    # ready imports the manifest, which imports this module
    from dotmac_work_orders.ready import READY

    starts = resolve_value(
        db, SERVICE_STARTS.domain, SERVICE_STARTS.key, tenant_id=tenant_id
    )
    open_ = WorkOrder.status.in_(("draft", "offered", *_PLANNED))
    if starts == "checked":
        unchecked = and_(
            WorkOrder.status == "completed",
            WorkOrder.work_type == "installation",
            ~exists().where(
                WorkOrderEvent.tenant_id == tenant_id,
                WorkOrderEvent.work_order_id == WorkOrder.id,
                WorkOrderEvent.event == READY,
            ),
        )
        open_ = or_(open_, unchecked)
    ids = [UUID(ref) for ref in refs]
    rows = db.scalars(
        select(WorkOrder)
        .where(
            WorkOrder.tenant_id == tenant_id,
            open_,
            or_(WorkOrder.service_id.in_(ids), WorkOrder.service_ref.in_(refs)),
        )
        .order_by(WorkOrder.created_at)
    )
    # a finished one is listed only while it waits for its check
    return [
        f"visit '{row.title}' ("
        + (
            "finished, waiting for its check"
            if row.status == "completed"
            else row.status.replace("_", " ")
        )
        + ")"
        for row in rows
    ]


def waited(
    db: Any, tenant_id: UUID, refs: Mapping[UUID, list[str]], until: Mapping[UUID, Any]
) -> dict[UUID, float]:
    """``services.waited``: the days each service's installation visits waited for
    the customer before ``until``. Today only choosing a time waits."""
    named = {ref: service for service, found in refs.items() for ref in found}
    if not named:
        return {}
    rows = db.execute(
        select(
            WorkOrder.id,
            WorkOrder.service_ref,
            WorkOrderEvent.event,
            WorkOrderEvent.occurred_at,
        )
        .join(WorkOrderEvent, WorkOrderEvent.work_order_id == WorkOrder.id)
        .where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrderEvent.tenant_id == tenant_id,
            WorkOrder.service_ref.in_(list(named)),
            WorkOrder.work_type == "installation",
            WorkOrderEvent.event.in_((WAITING, ANSWERED)),
        )
        .order_by(WorkOrderEvent.occurred_at)
    )
    since: dict[UUID, tuple[UUID, Any]] = {}
    found = dict.fromkeys(refs, 0.0)

    def add(service: UUID, start: Any, end: Any) -> None:
        stop = min(end, until.get(service, end))
        found[service] += max(0.0, (stop - start).total_seconds()) / 86400

    for visit, ref, event, at in rows:
        if event == WAITING:
            since.setdefault(visit, (named[ref], at))
        elif visit in since:
            add(*since.pop(visit), at)
    for service, start in since.values():
        if service in until:
            add(service, start, until[service])
    return found
