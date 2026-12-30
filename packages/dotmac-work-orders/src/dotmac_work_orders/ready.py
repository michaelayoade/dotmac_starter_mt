"""When a finished installation says its service is ready: one decision, asked
when it is done, when it is checked and by the job, and said once per visit."""

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_work_orders.manifest import READY_EVENT
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import US, keep
from dotmac_work_orders.settings import SERVICE_STARTS

#: The kept fact that it was said.
READY = "ready"


def said_ready(db: Session, tenant_id: object, visit_id: object) -> bool:
    return (
        db.scalar(
            select(WorkOrderEvent.id)
            .where(
                WorkOrderEvent.tenant_id == tenant_id,
                WorkOrderEvent.work_order_id == visit_id,
                WorkOrderEvent.event == READY,
            )
            .limit(1)
        )
        is not None
    )


def say_ready(db: Session, row: WorkOrder, *, checked: bool) -> None:
    """``checked``: staff have approved the finished visit."""
    if row.work_type != "installation" or not row.service_ref:
        return
    if row.order_line_id is None and row.sold_line_id is not None:
        # a sold project's step: the project says when the service is ready
        return
    starts = resolve_value(
        db, SERVICE_STARTS.domain, SERVICE_STARTS.key, tenant_id=row.tenant_id
    )
    if starts == "checked" and not checked:
        return
    if said_ready(db, row.tenant_id, row.id):
        return
    keep(db.connection(), row, READY, by=US, now=datetime.now(UTC))
    enqueue_event(
        db,
        tenant_id=row.tenant_id,
        event_type=READY_EVENT,
        payload={
            "visit_id": str(row.id),
            "service_ref": row.service_ref,
            "old_device": row.old_device or None,
            "change_request_id": str(row.change_request_id or "") or None,
        },
    )


__all__ = ["READY", "say_ready", "said_ready"]
