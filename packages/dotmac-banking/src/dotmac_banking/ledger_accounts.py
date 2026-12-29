"""Which ledger accounts a line may be booked to: the module that keeps the books
says it through ``banking.ledger_account_refusals``. Without one, none is
refused here."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from sqlalchemy.orm import Session

ACCOUNT_REFUSALS: Final = "banking.ledger_account_refusals"
#: Who booked money under a bank account's code, so its ledger account stays.
LEDGER_USES: Final = "banking.ledger_account_uses"


def used_by(db: Session, tenant_id: UUID, account_code: str) -> str:
    """Why the ledger account of this bank account is fixed, or ""."""
    found: Any = active_contributions(LEDGER_USES)
    for partner in found:
        if why := partner.target(db, tenant_id, account_code):
            return str(why)
    return ""


def refusal(
    db: Session, tenant_id: UUID, account_id: UUID, reason: str | None
) -> str | None:
    """Why the account takes no entry from a person, or None."""
    found: Any = active_contributions(ACCOUNT_REFUSALS)
    for partner in found:
        if why := partner.target(db, tenant_id, [account_id], reason):
            return why
    return None


__all__ = ["ACCOUNT_REFUSALS", "LEDGER_USES", "refusal", "used_by"]
