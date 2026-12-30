"""Whose a customer account is: asked of whoever knows accounts
(``customers_link``). Unknown where nobody does."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import partner
from sqlalchemy.orm import Session

ACCOUNT_PERSON: Final = "support_flows.account_person"


def account_person(db: Session, tenant_id: UUID, account_id: UUID) -> UUID | None:
    ask = partner(ACCOUNT_PERSON)
    return None if ask is None else ask(db, tenant_id, account_id)


__all__ = ["ACCOUNT_PERSON", "account_person"]
