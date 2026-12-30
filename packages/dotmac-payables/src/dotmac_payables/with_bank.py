"""Banking, as Payables asks it. ``bank_link`` answers.

With Banking, what has been paid is Banking's to keep: one payment, once, over
all bank files and payments by hand. Payables asks where a payment stands before
it moves one, and says in the same save what it paid, received or took back.
Without it the payment's own status, moved under the row's lock, is all there is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy.orm import Session

BANK: Final = "payables.bank"


@dataclass(frozen=True, slots=True)
class OurAccount:
    """One of the company's own accounts, as a refund needs it."""

    active: bool
    #: Our money is kept there: not a card, on which money is owed.
    our_money: bool
    currency_code: str
    ledger_account: str | None


class Bank(Protocol):
    def standing(
        self, db: Session, tenant_id: UUID, source_kind: str, source_id: UUID
    ) -> str | None:
        """None, "in a file", "paid by hand" or "paid"."""

    def claim(
        self, ctx: ListContext, source_kind: str, source_id: UUID, reference: str
    ) -> None:
        """Paid by hand: refused while it is in a file or paid."""

    def note_paid(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Money,
        ledger_account: str,
        reference: str,
        words: str,
        chosen_account: str,
    ) -> None:
        """After ``claim``, in the same save: what left the bank, after tax
        withheld."""

    def note_received(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Money,
        into: UUID | None,
        reference: str,
        words: str,
    ) -> None:
        """What came in by hand."""

    def release(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        reason: str,
        *,
        day: date | None,
        left: bool | None,
    ) -> None:
        """Taken back. ``left``: whether the money moved, as the person says;
        None where nobody was asked."""

    def account_paid_from(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        ledger_account: str,
        currency_code: str,
        chosen: str,
    ) -> UUID | None:
        """Our bank account the money leaves; None for a till. Refused where a
        person must say which of several."""

    def accounts_to_choose(
        self, db: Session, tenant_id: UUID, ledger_account: str | None
    ) -> Sequence[Suggestion]:
        """Only where several of our accounts share the ledger account."""

    def left_choices(
        self,
        db: Session,
        tenant_id: UUID,
        source_kind: str,
        source_id: UUID,
        *,
        coming_in: bool = False,
    ) -> Sequence[Suggestion]:
        """The answers to "did the money leave the bank?"; empty: not asked."""

    def our_account(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> OurAccount | None: ...


class _NoBank:
    """Without Banking: every payment is made by hand, no line of a bank is ever
    matched, and so nothing is asked or noted."""

    def standing(
        self, db: Session, tenant_id: UUID, source_kind: str, source_id: UUID
    ) -> str | None:
        return None

    def claim(
        self, ctx: ListContext, source_kind: str, source_id: UUID, reference: str
    ) -> None:
        return None

    def note_paid(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Money,
        ledger_account: str,
        reference: str,
        words: str,
        chosen_account: str,
    ) -> None:
        return None

    def note_received(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Money,
        into: UUID | None,
        reference: str,
        words: str,
    ) -> None:
        return None

    def release(
        self,
        ctx: ListContext,
        source_kind: str,
        source_id: UUID,
        reason: str,
        *,
        day: date | None,
        left: bool | None,
    ) -> None:
        return None

    def account_paid_from(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        ledger_account: str,
        currency_code: str,
        chosen: str,
    ) -> UUID | None:
        return None

    def accounts_to_choose(
        self, db: Session, tenant_id: UUID, ledger_account: str | None
    ) -> Sequence[Suggestion]:
        return ()

    def left_choices(
        self,
        db: Session,
        tenant_id: UUID,
        source_kind: str,
        source_id: UUID,
        *,
        coming_in: bool = False,
    ) -> Sequence[Suggestion]:
        return ()

    def our_account(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> OurAccount | None:
        return None


def bank() -> Bank:
    """The one that answers, or `_NoBank`. Banking can't leave while it holds an
    account or a claim, so a payment it knows of never meets `_NoBank`."""
    found: Bank | None = partner(BANK)
    return _NoBank() if found is None else found


def bank_runs() -> bool:
    return partner(BANK) is not None


__all__ = ["BANK", "Bank", "OurAccount", "bank", "bank_runs"]
