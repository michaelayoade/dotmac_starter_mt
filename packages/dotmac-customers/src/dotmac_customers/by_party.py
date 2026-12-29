"""Records that name a customer account, seen by the party it is."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_customers.models import CustomerAccount


def of_accounts(tenant_id: UUID, account: Any, what: Any) -> Any:
    """``(party, what)`` for records that name a customer account in ``account``."""
    return (
        select(CustomerAccount.party_id, what)
        .join_from(
            CustomerAccount,
            account.class_,
            (account.class_.tenant_id == tenant_id) & (account == CustomerAccount.id),
        )
        .where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.party_id.is_not(None),
        )
    )


__all__ = ["of_accounts"]
