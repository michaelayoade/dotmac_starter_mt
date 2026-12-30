"""Money-flows with Customers: how a customer is said, by name and number.

It is given an id the portal already found for the signed-in customer and never
looks for accounts itself. Without it an account is said without a name."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import get_account
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_money_flows.arrangement_records import CUSTOMER_NAMES_POINT


class _Names:
    def said(self, db: Session, tenant_id: UUID, customer_id: UUID) -> str | None:
        customer = get_account(
            db,
            scope=TenantScope(tenant_id),
            account_id=customer_id,
            required=False,
        )
        if customer is None:
            return None
        return f"{customer.display_name} ({customer.account_number})"


module = ModuleManifest(
    code="money_flows_customers",
    version="0.1.0",
    joins=("money_flows", "customers"),
    effects=("none",),
    contributions=(
        Contribution(CUSTOMER_NAMES_POINT, Partner("money_flows_customers", _Names())),
    ),
)

__all__ = ["module"]
