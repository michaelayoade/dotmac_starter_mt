"""What a campaign on a date of each person can ask of contracts. Runs exactly
when commercial agreements, customers and party run."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dotmac_customers.by_party import of_accounts
from dotmac_kernel.modules import ModuleManifest
from dotmac_party import dates
from sqlalchemy import func
from sqlalchemy.orm import Session

from dotmac_commercial_agreements.contract_models import CustomerContract


def _contract_ends(
    db: Session, tenant_id: UUID, day: date, leap: str
) -> dict[UUID, date]:
    last = func.coalesce(CustomerContract.last_day, CustomerContract.ends_on)
    rows = db.execute(
        of_accounts(tenant_id, CustomerContract.customer_id, last).where(
            CustomerContract.status.in_(("open", "notice")), last == day
        )
    )
    return {party: day for party, _ in rows}


dates.offer(
    dates.PersonDate("contract_ends", "Contract ends", _contract_ends, yearly=False),
)

module = ModuleManifest(
    code="commercial_agreements_dates",
    version="0.1.0",
    joins=("commercial_agreements", "customers", "party"),
    effects=("none",),
)

__all__ = ["module"]
