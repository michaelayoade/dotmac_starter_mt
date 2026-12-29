"""The visits a person is on, for who narrows its own records by them."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from dotmac_work_orders.models import WorkOrder, WorkOrderAssignment


class OwnVisits:
    def of(self, person_id: UUID) -> tuple[str, Any]:
        """The field a record names a visit by, and a select of the ids of the
        visits assigned to this person."""
        assigned = select(WorkOrderAssignment.work_order_id).where(
            WorkOrderAssignment.assignee_id == person_id,
            WorkOrderAssignment.active.is_(True),
        )
        return "visit_id", select(WorkOrder.id).where(
            or_(
                WorkOrder.current_assignee_id == person_id,
                WorkOrder.id.in_(assigned),
            )
        )


__all__ = ["OwnVisits"]
