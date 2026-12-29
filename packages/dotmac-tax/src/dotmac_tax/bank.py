"""What tax asks of whoever keeps the bank accounts, without importing it."""

from __future__ import annotations

from datetime import date
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.money import Money
from sqlalchemy.orm import Session

BANK_POINT: Final = "tax.bank"


class Bank(Protocol):
    def options(self, ctx: Any) -> list[tuple[str, str]]:
        """Accounts in use that name a ledger account: (id, name)."""
        ...

    def account(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> tuple[UUID, str] | None:
        """The account's ledger account and currency."""
        ...

    def out(
        self,
        ctx: Any,
        account_id: UUID,
        day: date,
        amount: Money,
        ref: str,
        words: str,
        *,
        reference: str = "",
        again: str = "",
    ) -> None:
        """Money left this account; it is noted so a line can be matched.
        ``reference``: the payment's own, as the bank's line will show it.
        ``again``: a new try of a note that never arrived."""
        ...

    def noted(self, db: Session, tenant_id: UUID, ref: str) -> bool:
        """Whether the note has arrived."""
        ...

    def standing(self, db: Session, tenant_id: UUID, ref: str) -> bool:
        """Whether the note is there and was not withdrawn."""
        ...

    def held(self, db: Session, tenant_id: UUID, ref: str) -> str | None:
        """Why the note of this money cannot be taken back, or None. Locks
        what it reads until the save ends."""
        ...

    def back(self, ctx: Any, ref: str, reason: str) -> None:
        """It did not leave after all."""
        ...


def bank() -> Bank | None:
    try:
        entries = active_contributions(BANK_POINT)
    except ContributionError:
        return None
    for entry in entries:
        if isinstance(entry, Partner):
            return entry.target  # type: ignore[return-value]
    return None


__all__ = ["BANK_POINT", "Bank", "bank"]
