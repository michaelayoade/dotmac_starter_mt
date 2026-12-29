"""The customer's name shown before a device of theirs is reset, given to
`network_control`."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers.models import CustomerAccount


def account_name(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    return (
        db.scalar(
            select(CustomerAccount.display_name).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.id == account_id,
            )
        )
        or ""
    )


__all__ = ["account_name"]
