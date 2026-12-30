"""Claims and advances through the bank file.

An application that composes banking takes `module_paid_by_bank` in place of
the plain manifest. It contributes what is ready to be paid, and makes the
bank's record of who was paid the one both roads ask: in a file or by hand,
never both.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_banking import (
    PAYMENT_SOURCES,
    NotReadyV1,
    Paid,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
    accounts_to_choose,
    claim_by_hand,
    left_choices,
    note_paid_out,
    note_received,
    payment_standing,
    payment_writes,
    release_by_hand,
)
from dotmac_kernel.models import Base
from dotmac_kernel.modules import Contribution
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import claim_received, money, steps
from dotmac_expenses.contracts import InvalidLifecycle
from dotmac_expenses.liability import claim_liability_outstanding
from dotmac_expenses.manifest import module
from dotmac_expenses.models import (
    CashAdvance,
    ClaimLiability,
    ClaimStatus,
    ExpenseClaim,
)
from dotmac_expenses.money_settings import PROPOSED_BANK
from dotmac_expenses.refusals import refusals


class _BankRecord:
    """Banking's record of who was paid."""

    @property
    def writes(self) -> tuple[type[Base], ...]:
        return payment_writes()

    def claim(self, ctx: Any, kind: str, source_id: UUID, ref: str) -> None:
        claim_by_hand(ctx, kind, source_id, ref)

    def paid_out(self, ctx: Any, kind: str, source_id: UUID, **said: Any) -> None:
        note_paid_out(ctx, kind, source_id, **said)

    def release(
        self,
        ctx: Any,
        kind: str,
        source_id: UUID,
        reason: str,
        day: date,
        left: bool | None,
    ) -> None:
        release_by_hand(ctx, kind, source_id, reason, day=day, left=left)

    def left_choices(
        self,
        db: Session,
        tenant_id: UUID,
        kind: str,
        source_id: UUID,
        coming_in: bool = False,
    ) -> Any:
        return left_choices(db, tenant_id, kind, source_id, coming_in=coming_in)

    def received(
        self,
        ctx: Any,
        kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Decimal,
        currency_code: str,
        ledger_account: UUID,
        reference: str,
        words: str,
        bank_account: str,
    ) -> None:
        note_received(
            ctx,
            kind,
            source_id,
            day=day,
            amount=Money.of(amount, currency(currency_code)),
            ledger_account=str(ledger_account),
            reference=reference,
            words=words,
            bank_account=bank_account,
        )

    def accounts_to_choose(self, db: Session, tenant_id: UUID) -> Any:
        return accounts_to_choose(db, tenant_id)

    def standing(self, db: Session, tenant_id: UUID, kind: str, source_id: UUID) -> Any:
        return payment_standing(db, tenant_id, kind, source_id)


def _proposed(db: Session, tenant_id: UUID) -> UUID | None:
    try:
        return UUID(resolve(db, PROPOSED_BANK, tenant_id=tenant_id).strip())
    except ValueError:
        return None


def _paid_from(done: PaidByBankV1) -> UUID:
    """The ledger account of the company account the file paid from."""
    try:
        return UUID(done.cash_account_ref or "")
    except ValueError:
        raise InvalidLifecycle(
            "name the ledger account on the paying bank account first"
        ) from None


def _ready(
    db: Session,
    tenant_id: UUID,
    *,
    kind: str,
    source_id: UUID,
    document_id: UUID,
    person: UUID,
    amount: Money,
    reference: str,
    due_on: date,
) -> ReadyToPayV1 | NotReadyV1:
    payee = money.payee_of(db, tenant_id, document_id)
    if payee is None or not (
        payee.bank_code and payee.account_name and payee.account_secret_sealed
    ):
        return NotReadyV1("no account to pay to")
    return ReadyToPayV1(
        source_kind=kind,
        source_id=source_id,
        payee_ref=f"employee:{person}",
        payee_name=payee.account_name,
        bank_code=payee.bank_code,
        account_row=payee,
        account_column="account_secret_sealed",
        check_subject=("expense_payee", str(payee.id), "account_secret_sealed"),
        amount=amount,
        proposed_account_id=_proposed(db, tenant_id),
        reference=reference[:35],
        due_on=due_on,
    )


def _claims_waiting(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(ClaimLiability.id).where(
                ClaimLiability.tenant_id == tenant_id,
                ClaimLiability.status.in_(("open", "partially_settled")),
                ClaimLiability.paid_by == "person",
            )
        )
    )


def _read_claim(
    db: Session, tenant_id: UUID, source_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    liability = db.scalar(
        select(ClaimLiability).where(
            ClaimLiability.tenant_id == tenant_id, ClaimLiability.id == source_id
        )
    )
    if liability is None:
        return None
    claim = db.scalar(
        select(ExpenseClaim).where(
            ExpenseClaim.tenant_id == tenant_id,
            ExpenseClaim.id == liability.claim_id,
        )
    )
    owed = claim_liability_outstanding(liability)
    if claim is None or claim.status != ClaimStatus.APPROVED:
        return NotReadyV1("the claim is not approved")
    if liability.status == "reversed" or owed <= 0:
        return NotReadyV1("nothing is owed")
    if why := (
        claim_received.why_ended(db, tenant_id, claim.id)
        or claim_received.why_paid_there(db, tenant_id, claim.id)
        or claim_received.why_not_paid_twice(db, tenant_id, claim.id)
    ):
        return NotReadyV1(why)
    return _ready(
        db,
        tenant_id,
        kind=money.CLAIM_SOURCE,
        source_id=liability.id,
        document_id=claim.id,
        person=liability.claimant_party_id,
        amount=Money.of(owed, currency(liability.currency_code)),
        reference=claim.reference,
        due_on=claim.claim_date,
    )


def _claim_paid(ctx: Any, done: PaidByBankV1) -> list[Paid]:
    """A refusal is said the framework's way: banking leaves that line out."""
    with refusals():
        return _settle_claim(ctx, done)


def _settle_claim(ctx: Any, done: PaidByBankV1) -> list[Paid]:
    liability = money._liability(ctx, done.source_id)
    _, booking = money._settle(
        ctx,
        liability,
        claim_liability_outstanding(liability),
        reference=f"bank:{done.reference}",
        day=done.day,
        kind="claim_payment",
        from_account=_paid_from(done),
    )
    claim = money._claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=liability.claim_id)
    step = steps.kept(claim, money.PAY_PERMISSION)
    command, said = steps.command_of(ctx.db, [step], then=True)
    return [Paid(command, said, booking)]


def _advances_waiting(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(CashAdvance.id).where(
                CashAdvance.tenant_id == tenant_id,
                CashAdvance.status == "approved",
                CashAdvance.kind == "advance",
            )
        )
    )


def _read_advance(
    db: Session, tenant_id: UUID, source_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    advance = db.scalar(
        select(CashAdvance).where(
            CashAdvance.tenant_id == tenant_id, CashAdvance.id == source_id
        )
    )
    if advance is None:
        return None
    if advance.status != "approved" or advance.approved_amount is None:
        return NotReadyV1("the advance is not waiting to be paid")
    return _ready(
        db,
        tenant_id,
        kind=money.ADVANCE_SOURCE,
        source_id=advance.id,
        document_id=advance.id,
        person=advance.person_party_id,
        amount=Money.of(advance.approved_amount, currency(advance.currency_code)),
        reference=advance.reference,
        due_on=advance.requested_on,
    )


def _advance_paid(ctx: Any, done: PaidByBankV1) -> list[Paid]:
    """The advance's own step and entry, run by banking with its line."""
    with refusals():
        step, booking = money._pay_out(
            ctx,
            money._advance(ctx, done.source_id),
            _paid_from(done),
            done.day,
            done.reference,
            by_bank=True,
        )
        command, said = steps.command_of(ctx.db, [step], then=True)
        return [Paid(command, said, booking)]


SOURCES = (
    PaymentSource(
        source_kind=money.CLAIM_SOURCE,
        right=money.PAY_PERMISSION,
        waiting=_claims_waiting,
        read=_read_claim,
        paid=_claim_paid,
    ),
    PaymentSource(
        source_kind=money.ADVANCE_SOURCE,
        right=money.PAY_PERMISSION,
        waiting=_advances_waiting,
        read=_read_advance,
        paid=_advance_paid,
    ),
)

money.use_paid_once(_BankRecord())

module_paid_by_bank = replace(
    module,
    dependencies=(*module.dependencies, "banking"),
    # required here, so no longer only worked with
    works_with=tuple(x for x in module.works_with if x != "banking"),
    contributions=(
        *module.contributions,
        *(Contribution(PAYMENT_SOURCES, source) for source in SOURCES),
    ),
)

__all__ = ["SOURCES", "module_paid_by_bank"]
