"""The accounts a customer may be told to pay into, handed to whoever prints
invoices. Only accounts marked for it, open and not private; nothing else."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy.orm import Session

from dotmac_banking.customer_accounts import (
    CustomerAccount,
    accounts_for_customers,
)


class _InvoiceAccounts:
    def details(
        self, db: Session, tenant_id: UUID, account_code: str, currency: str
    ) -> dict[str, str | None] | None:
        """What an invoice prints, or None when the account may not be shown."""
        for found in accounts_for_customers(db, tenant_id, currency):
            if found.account_code == account_code:
                return _said(found)
        return None

    def offered(
        self, db: Session, tenant_id: UUID, currency: str
    ) -> list[dict[str, str | None]]:
        """Every account customers may transfer to, for a portal or a message."""
        return [_said(one) for one in accounts_for_customers(db, tenant_id, currency)]


def _said(found: CustomerAccount) -> dict[str, str | None]:
    return {
        "bank_name": found.bank_name,
        "account_name": found.account_name,
        "account_reference": found.number,
        "routing_code": found.routing_code,
    }


PARTNER: Final = Partner("bank_accounts", _InvoiceAccounts())

__all__ = ["PARTNER"]
