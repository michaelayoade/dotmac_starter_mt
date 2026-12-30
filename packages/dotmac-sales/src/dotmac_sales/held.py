"""``work_orders.order_held``: whether a sold line's order waits for money."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.models import SalesOrder, SalesOrderLine


def line_held(db: Session, tenant_id: UUID, line_id: UUID) -> bool:
    order = db.scalar(
        select(SalesOrder)
        .join(SalesOrderLine, SalesOrderLine.order_id == SalesOrder.id)
        .where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrderLine.tenant_id == tenant_id,
            SalesOrderLine.id == line_id,
        )
    )
    # the state, not `held_by`: that stays on an order paid again. The state
    # comes with sales' own waiting for money; until then nothing is held.
    return order is not None and order.status == "waiting_payment"


__all__ = ["line_held"]
