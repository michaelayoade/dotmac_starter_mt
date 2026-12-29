"""Who the order of a sold visit was for. Runs exactly while work_orders, sales and
customers all run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import accounts_seen
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_work_orders import SALE_PERSON_POINT
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.models import SalesOrder
from dotmac_sales.order_of_line import order_of


def person_of_sale(
    db: Session, tenant_id: UUID, order_id: UUID | None, line_id: UUID | None
) -> UUID | None:
    order_id = order_of(db, tenant_id, order_id, line_id)
    if order_id is None:
        return None
    seen = accounts_seen(tenant_id).subquery()
    return db.scalar(
        select(seen.c.party_id)
        .join(
            SalesOrder,
            (SalesOrder.tenant_id == seen.c.tenant_id)
            & (SalesOrder.customer_ref == seen.c.id),
        )
        .where(SalesOrder.tenant_id == tenant_id, SalesOrder.id == order_id)
    )


module = ModuleManifest(
    code="work_orders_sale_customer",
    version="0.1.0",
    joins=("work_orders", "sales", "customers"),
    effects=("none",),
    contributions=(
        Contribution(
            SALE_PERSON_POINT, Partner("work_orders_sale_customer", person_of_sale)
        ),
    ),
)

__all__ = ["module", "person_of_sale"]
