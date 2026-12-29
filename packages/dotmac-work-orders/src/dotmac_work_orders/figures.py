"""The measures of visits and technicians, one line per finished visit. A visit's
person is who it was assigned to when it was finished; a finished visit is never
handed over."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.dataset_query import (
    computed,
    equals,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.display import company_zone
from dotmac_kernel.measures import Measure
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import literal, select

from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import AGREED, HELD, SENT_BACK
from dotmac_work_orders.settings import RIGHT_FIRST_DAYS

SEE_ALL: Final = "work_orders.figures.read_all"
_DATA: Final = "work_orders.finished_visits"
_JUDGED = ("installation", "repair")


def _visits(db: Any, tenant_id: UUID, ids: Sequence[UUID]) -> list[Any]:
    return list(
        db.scalars(
            select(WorkOrder).where(
                WorkOrder.tenant_id == tenant_id, WorkOrder.id.in_(ids)
            )
        )
    )


def days_agreed(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Each day agreed, oldest first, with who asked for it."""
    zone = company_zone(db, scope.tenant_id)
    lines: dict[UUID, list[str]] = {}
    for visit_id, said in db.execute(
        select(WorkOrderEvent.work_order_id, WorkOrderEvent.payload)
        .where(
            WorkOrderEvent.tenant_id == scope.tenant_id,
            WorkOrderEvent.work_order_id.in_(ids),
            WorkOrderEvent.event == AGREED,
        )
        .order_by(WorkOrderEvent.occurred_at)
    ):
        if not said.get("for"):
            continue
        when = datetime.fromisoformat(str(said["for"]))
        when = when if when.tzinfo else when.replace(tzinfo=UTC)
        who = "the customer" if said.get("by") == "customer" else "us"
        lines.setdefault(visit_id, []).append(
            f"{when.astimezone(zone):%Y-%m-%d %H:%M}, asked by {who}"
        )
    return {visit_id: "; ".join(found) for visit_id, found in lines.items()}


def _on_day(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, bool]:
    """Finished on or before the day first agreed; no agreed day: not measured."""
    first: dict[UUID, datetime] = {}
    rows = db.execute(
        select(
            WorkOrderEvent.work_order_id, WorkOrderEvent.event, WorkOrderEvent.payload
        )
        .where(
            WorkOrderEvent.tenant_id == scope.tenant_id,
            WorkOrderEvent.work_order_id.in_(ids),
            WorkOrderEvent.event.in_((AGREED, HELD)),
        )
        .order_by(WorkOrderEvent.occurred_at)
    )
    for visit_id, what, said in rows:
        if what == HELD:  # a day lost to unpaid money isn't the technician's
            first.pop(visit_id, None)
        elif visit_id not in first and said.get("for"):
            first[visit_id] = datetime.fromisoformat(str(said["for"]))
    zone = company_zone(db, scope.tenant_id)
    return {
        row.id: row.completed_at.astimezone(zone).date()
        <= first[row.id].astimezone(zone).date()
        for row in _visits(db, scope.tenant_id, list(first))
        if row.completed_at is not None
    }


def _right_first(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, bool]:
    """Never sent back as not good, and no other visit asked at that service
    within the days after this one; the second is not measured until they are
    over."""
    days = resolve_value(
        db, RIGHT_FIRST_DAYS.domain, RIGHT_FIRST_DAYS.key, tenant_id=scope.tenant_id
    )
    within, now = timedelta(days=int(str(days or 0))), datetime.now(UTC)
    if not within:
        return {}
    finished = [
        row
        for row in _visits(db, scope.tenant_id, ids)
        if row.work_type in _JUDGED and row.completed_at is not None
    ]
    # sent back once: not right the first time, and that is known at once
    returned = set(
        db.scalars(
            select(WorkOrderEvent.work_order_id).where(
                WorkOrderEvent.tenant_id == scope.tenant_id,
                WorkOrderEvent.work_order_id.in_([row.id for row in finished]),
                WorkOrderEvent.event == SENT_BACK,
            )
        )
    )
    said = {row.id: False for row in finished if row.id in returned}
    judged = [
        row
        for row in finished
        if row.id not in returned
        and row.service_ref
        and row.completed_at + within <= now
    ]
    if not judged:
        return said
    later = db.execute(
        select(WorkOrder.id, WorkOrder.service_ref, WorkOrder.created_at).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.service_ref.in_({row.service_ref for row in judged}),
            WorkOrder.status != "canceled",
        )
    ).all()
    return said | {
        row.id: not any(
            other != row.id
            and ref == row.service_ref
            and row.completed_at < made <= row.completed_at + within
            for other, ref, made in later
        )
        for row in judged
    }


def _travel(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, float]:
    return {
        row.id: round((row.arrived_at - row.en_route_at).total_seconds() / 3600, 2)
        for row in _visits(db, scope.tenant_id, ids)
        if row.arrived_at and row.en_route_at and row.arrived_at >= row.en_route_at
    }


def _worked(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, float]:
    return {
        row.id: round(row.total_active_seconds / 3600, 2)
        for row in _visits(db, scope.tenant_id, ids)
        if row.total_active_seconds
    }


FINISHED: Final[Dataset] = query_dataset(
    code=_DATA,
    label="Finished visits",
    permission="work_orders.visit.read",
    model=WorkOrder,
    organisation=WorkOrder.tenant_id,
    key="id",
    sees_all=SEE_ALL,
    own=lambda viewer: WorkOrder.installer_id == viewer.person_id,
    period=WorkOrder.completed_at,
    fields=(
        field("id", WorkOrder.id, "Id"),
        field(
            "at", WorkOrder.completed_at, "Finished", ColumnType.DATETIME, uses=Use.LIST
        ),
        field("record_kind", literal("work_orders.visit"), "Kind", uses=Use.LIST),
        field("record", WorkOrder.public_id, "Visit", uses=Use.LIST),
        field(
            "person_id", WorkOrder.installer_id, "Installer", uses=Use.LIST | Use.FILTER
        ),
        field("work_type", WorkOrder.work_type, "Sort", uses=Use.LIST | Use.FILTER),
    ),
    filters=(equals("person_id"), equals("work_type")),
    computed=(
        computed(
            "on_day",
            "On the agreed day",
            _on_day,
            type=ColumnType.BOOLEAN,
            uses=Use.LIST,
        ),
        computed(
            "right_first",
            "Right the first time",
            _right_first,
            type=ColumnType.BOOLEAN,
            uses=Use.LIST,
        ),
        computed(
            "travel_hours",
            "Travel hours",
            _travel,
            type=ColumnType.DECIMAL,
            uses=Use.LIST,
        ),
        computed(
            "work_hours",
            "Work hours",
            _worked,
            type=ColumnType.DECIMAL,
            uses=Use.LIST,
        ),
    ),
)


def _measure(
    code: str,
    label: str,
    meaning: str,
    operation: str,
    unit: str,
    higher: bool | None,
    value: str = "",
    **where: str,
) -> Measure:
    return Measure(
        f"work_orders.{code}",
        label,
        meaning,
        _DATA,
        operation,
        unit,
        higher,
        value=value,
        team="",
        where=where,
    )


MEASURES: Final = (
    _measure(
        "visits_finished",
        "Visits finished",
        "Visits finished in the period.",
        "count",
        "count",
        True,
    ),
    _measure(
        "on_agreed_day",
        "Visits on the agreed day",
        "Finished on or before the day first agreed, of those with an agreed day.",
        "share",
        "share",
        True,
        "on_day",
    ),
    _measure(
        "installed_on_day",
        "Installed on the promised day",
        "Installations finished on or before the day first agreed, of those with "
        "an agreed day.",
        "share",
        "share",
        True,
        "on_day",
        work_type="installation",
    ),
    _measure(
        "right_first_time",
        "Right the first time",
        "Installations and repairs never sent back as not good, with no other "
        "visit asked at that service within the set days after; a yes only once "
        "those days are over. Faults reported without a visit are not counted.",
        "share",
        "share",
        True,
        "right_first",
    ),
    _measure(
        "travel_time",
        "Travel time",
        "Hours from setting off to arriving, of the visits finished.",
        "sum",
        "hours",
        None,
        "travel_hours",
    ),
    _measure(
        "work_time",
        "Work time",
        "Hours worked, pauses left out, of the visits finished.",
        "sum",
        "hours",
        None,
        "work_hours",
    ),
)

__all__ = ["FINISHED", "MEASURES", "SEE_ALL"]
