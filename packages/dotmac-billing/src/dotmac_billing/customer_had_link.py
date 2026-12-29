"""What billing answers before an account nobody used is closed: any charge,
document, draft, goodwill or payment on one of its billing accounts. Runs
exactly when billing and customers run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.standing import EVER_HAD_POINT
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_billing.queries import customer_has_history


class _Billed:
    label = "Billing: a charge, an invoice, a draft, goodwill or a payment"

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        return customer_has_history(
            db, scope=TenantScope(tenant_id), customer_id=account_id
        )


module = ModuleManifest(
    code="billing_customers_had",
    version="0.1.0",
    joins=("billing", "customers"),
    effects=("none",),
    contributions=(
        Contribution(EVER_HAD_POINT, Partner("billing.history", _Billed())),
    ),
)

__all__ = ["module"]
