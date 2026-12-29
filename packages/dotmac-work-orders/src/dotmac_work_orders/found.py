"""Visits another application may find, to name one on a record there."""

from __future__ import annotations

from typing import Final

from dotmac_kernel import other_work

from dotmac_work_orders.models import WorkOrder

FIND_RIGHT: Final = "work_orders.visit.find_share"

other_work.can_be_found(
    other_work.Findable(
        "visit",
        FIND_RIGHT,
        WorkOrder,
        number="public_id",
        closed=("completed_at", "canceled_at"),
        live=lambda model: (model.active.is_(True),),
        project=lambda db, tenant_id, visit: str(visit.project_name or ""),
    )
)
