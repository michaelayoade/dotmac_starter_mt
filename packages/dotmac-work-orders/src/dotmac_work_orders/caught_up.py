"""What was said ready, read again: for the daily catch-ups of who listens to
``READY_EVENT``. Only reads, and only visits of which it was said."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_work_orders.models import WorkOrder, WorkOrderEvent


def _said(tenant_id: UUID, *columns: Any) -> Any:
    # ready imports the manifest, which imports this module
    from dotmac_work_orders.ready import READY

    return (
        select(*columns)
        .join(
            WorkOrderEvent,
            (WorkOrderEvent.tenant_id == WorkOrder.tenant_id)
            & (WorkOrderEvent.work_order_id == WorkOrder.id),
        )
        .where(WorkOrder.tenant_id == tenant_id, WorkOrderEvent.event == READY)
    )


class VisitNow:
    """``projects.visits``: a visit as it stands, for the step that asked."""

    def finished_at(
        self, db: Session, tenant_id: UUID, visit_id: UUID
    ) -> datetime | None:
        return db.scalar(
            select(WorkOrder.completed_at).where(
                WorkOrder.tenant_id == tenant_id, WorkOrder.id == visit_id
            )
        )


class ReadyVisits:
    def done(
        self, db: Session, tenant_id: UUID, request_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[str, datetime]]:
        """Change request to the device the visit took away ("" for none) and
        when the visit was finished."""
        found = db.execute(
            _said(
                tenant_id,
                WorkOrder.change_request_id,
                WorkOrder.old_device,
                WorkOrder.completed_at,
                WorkOrderEvent.occurred_at,
            ).where(WorkOrder.change_request_id.in_(list(request_ids)))
        )
        return {
            request: (old or "", completed or said)
            for request, old, completed, said in found
        }

    def ready(
        self, db: Session, tenant_id: UUID, since: datetime
    ) -> list[tuple[str, datetime]]:
        """``(service reference, when it was said)`` since then."""
        found = db.execute(
            _said(tenant_id, WorkOrder.service_ref, WorkOrderEvent.occurred_at)
            .where(
                WorkOrder.service_ref.is_not(None),
                WorkOrderEvent.occurred_at >= since,
            )
            .order_by(WorkOrderEvent.occurred_at)
        )
        return [(ref, at) for ref, at in found if ref]


def installed_for(db: Session, tenant_id: UUID, service_refs: Sequence[str]) -> bool:
    """Whether an installation visit for one of these services was finished,
    one of a sold project's too."""
    return (
        db.scalar(
            select(WorkOrder.id)
            .where(
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.work_type == "installation",
                WorkOrder.service_ref.in_(list(service_refs)),
                WorkOrder.completed_at.is_not(None),
            )
            .limit(1)
        )
        is not None
    )


__all__ = ["ReadyVisits", "installed_for"]
