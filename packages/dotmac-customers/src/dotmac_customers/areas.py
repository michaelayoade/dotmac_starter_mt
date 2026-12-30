"""The area a customer is in, for modules that count by area."""

from __future__ import annotations

from datetime import datetime, tzinfo
from uuid import UUID

from dotmac_kernel.record_as_it_stood import as_it_stood
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers.models import CustomerAddress

__all__ = ["main_area", "main_areas_on"]


def main_area(db: Session, tenant_id: UUID, customer_id: UUID) -> UUID | None:
    """The place of the main address, else of the first one; None: no address."""
    return db.scalar(
        select(CustomerAddress.area_id)
        .where(
            CustomerAddress.tenant_id == tenant_id,
            CustomerAddress.account_id == customer_id,
        )
        .order_by(CustomerAddress.main.desc(), CustomerAddress.created_at)
        .limit(1)
    )


def main_areas_on(
    db: Session, tenant_id: UUID, moment: datetime, *, zone: tzinfo, now: datetime
) -> dict[str, str]:
    """``{customer id: area id}`` of the main address, else the first one, as
    they stood just before ``moment``; `NotKept` where that isn't known."""
    stood = as_it_stood(
        db,
        tenant_id,
        CustomerAddress.__table__,  # type: ignore[arg-type]
        ("account_id", "area_id", "main", "created_at"),
        moment,
        zone=zone,
        now=now,
    )
    found: dict[str, str] = {}
    for row in sorted(
        stood.values(), key=lambda x: (not x["main"], str(x["created_at"]))
    ):
        found.setdefault(row["account_id"], row["area_id"])
    return found
