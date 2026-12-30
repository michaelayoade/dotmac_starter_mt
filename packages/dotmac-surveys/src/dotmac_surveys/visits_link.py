"""Surveys with Work orders: whom to ask about a finished visit."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_work_orders.models import WorkOrder
from sqlalchemy.orm import Session

from dotmac_surveys.sending import DONE_VISIT


def done_visit(
    db: Session, tenant_id: UUID, visit_id: UUID
) -> tuple[datetime, UUID, str] | None:
    """When it was finished, whose it was and its number. Never who did it: a
    rating is of the visit, not a score of a person."""
    row = db.get(WorkOrder, visit_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.customer_id is None
        or row.completed_at is None
    ):
        return None
    return row.completed_at, row.customer_id, row.public_id


module = ModuleManifest(
    code="surveys_visits",
    version="0.1.0",
    joins=("surveys", "work_orders"),
    effects=("none",),
    contributions=(Contribution(DONE_VISIT, Partner("surveys_visits", done_visit)),),
)

__all__ = ["done_visit", "module"]
