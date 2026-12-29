"""A campaign on a date of each person can keep to resellers' customers, or to
the others. Runs exactly when reseller management, customers and party run."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_customers.by_party import of_accounts
from dotmac_kernel.modules import ModuleManifest
from dotmac_party import dates
from sqlalchemy.orm import Session

from dotmac_reseller_management.models import ResellerCustomerAccountBinding


def _resellers(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [("yes", "A reseller's customers"), ("no", "Not a reseller's")]


def _of_reseller(
    db: Session, tenant_id: UUID, ids: Sequence[UUID], value: str
) -> set[UUID]:
    bound = ResellerCustomerAccountBinding
    linked = of_accounts(tenant_id, bound.customer_id, bound.account_id)
    rows = db.execute(
        linked.where(
            linked.selected_columns.party_id.in_(ids), bound.ended_at.is_(None)
        )
    )
    theirs = {party for party, _ in rows}
    return theirs if value == "yes" else set(ids) - theirs


dates.offer(
    dates.Narrow("reseller", _resellers, _of_reseller),
)

module = ModuleManifest(
    code="reseller_dates",
    version="0.1.0",
    joins=("reseller_management", "customers", "party"),
    effects=("none",),
)

__all__ = ["module"]
