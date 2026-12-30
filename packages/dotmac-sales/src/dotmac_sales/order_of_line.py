"""The order a sold line stands in."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.models import SalesOrderLine


def order_of(
    db: Session, tenant_id: UUID, order_id: UUID | None, line_id: UUID | None
) -> UUID | None:
    """The order named, else the order of the line named."""
    if order_id is None and line_id is not None:
        return db.scalar(
            select(SalesOrderLine.order_id).where(
                SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id == line_id
            )
        )
    return order_id
