"""What an account nobody used is asked about here before it is closed: a
service order naming it by its id or its account number. Runs exactly when
service orders and customers run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import accounts_seen
from dotmac_customers.standing import EVER_HAD_POINT
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_service_orders.models import ServiceOrder


class _Orders:
    label = "Service orders"

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        seen = accounts_seen(tenant_id).subquery()
        number = db.scalar(select(seen.c.number).where(seen.c.id == account_id))
        named = [str(account_id)] + ([str(number)] if number else [])
        found = select(ServiceOrder.id).where(
            ServiceOrder.tenant_id == tenant_id,
            ServiceOrder.customer_reference.in_(named),
        )
        return db.scalar(found.limit(1)) is not None


module = ModuleManifest(
    code="service_orders_customers_had",
    version="0.1.0",
    joins=("service_orders", "customers"),
    effects=("none",),
    contributions=(
        Contribution(EVER_HAD_POINT, Partner("service_orders.orders", _Orders())),
    ),
)

__all__ = ["module"]
