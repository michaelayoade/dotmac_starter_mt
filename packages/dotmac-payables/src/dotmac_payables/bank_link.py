"""Payables with Banking: what has been paid, the notes of money at the bank,
and approved supplier payments handed to the bank file. Runs exactly when both
run.

Banking claims a source as paid once, over all files; ``_paid`` records the
payment and books it in the same save.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from functools import partial
from uuid import UUID

from dotmac_banking import (
    PAYMENT_SOURCES,
    NotReadyV1,
    Paid,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
    account_paid_from,
    accounts_to_choose,
    claim_by_hand,
    left_choices,
    list_bank_accounts,
    note_paid_out,
    note_received,
    payment_standing,
    release_by_hand,
)
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import received, service
from dotmac_payables.bank_questions import BY_BANK
from dotmac_payables.bills import SOURCE_KIND, paid_by_bank_file
from dotmac_payables.contracts import SupplierPaymentStatus
from dotmac_payables.models import SupplierPayment
from dotmac_payables.records import (
    SheetStatus,
    SupplierBankAccount,
    SupplierPaymentSheet,
)
from dotmac_payables.with_bank import BANK, OurAccount
from dotmac_payables.withholding import why_not_as_approved


def _by_bank(db: Session, tenant_id: UUID, one: UUID | None = None) -> Sequence[UUID]:
    """The approved payments (or ``one``) that were said to go in a bank file."""
    said = select(SupplierPaymentSheet.payment).where(
        SupplierPaymentSheet.tenant_id == tenant_id,
        SupplierPaymentSheet.status == SheetStatus.APPROVED,
        SupplierPaymentSheet.paid_by == BY_BANK,
        SupplierPaymentSheet.payment.is_not(None),
    )
    if one is not None:
        said = said.where(SupplierPaymentSheet.payment == str(one))
    return [UUID(str(found)) for found in db.scalars(said)]


def _waiting(db: Session, tenant_id: UUID) -> Sequence[UUID]:
    return list(
        db.scalars(
            select(SupplierPayment.id)
            .where(
                SupplierPayment.tenant_id == tenant_id,
                SupplierPayment.status == SupplierPaymentStatus.APPROVED,
                SupplierPayment.supplier_bank_account_id.is_not(None),
                SupplierPayment.id.in_(_by_bank(db, tenant_id)),
            )
            .order_by(SupplierPayment.value_date, SupplierPayment.number)
        )
    )


def _read(
    db: Session, tenant_id: UUID, payment_id: UUID
) -> ReadyToPayV1 | NotReadyV1 | None:
    payment = db.get(SupplierPayment, payment_id)
    if payment is None or payment.tenant_id != tenant_id:
        return None
    if payment.status != SupplierPaymentStatus.APPROVED:
        return NotReadyV1("the payment is not approved and unpaid")
    if not _by_bank(db, tenant_id, payment.id):
        return NotReadyV1(
            "it was approved to be paid by hand: cancel it and approve it again"
        )
    if payment.supplier_bank_account_id is None:
        return NotReadyV1("there was no supplier bank account at approval")
    if service.account_changed(db, payment):
        return NotReadyV1("the supplier's bank account changed since approval")
    account = db.get(SupplierBankAccount, payment.supplier_bank_account_id)
    if account is None or not account.number_secret_sealed:
        return NotReadyV1("the supplier's account has no number")
    if why := received.payment_held(db, tenant_id, payment.id):
        return NotReadyV1(why)
    if why := why_not_as_approved(db, payment):
        return NotReadyV1(why)
    return ReadyToPayV1(
        source_kind=SOURCE_KIND,
        source_id=payment.id,
        payee_ref=f"supplier:{payment.supplier_ref}",
        payee_name=payment.supplier_name_snapshot,
        bank_code=account.bank_code,
        account_row=account,
        account_column="number_secret_sealed",
        check_subject=("payables.supplier_bank_account", str(account.id), "number"),
        amount=Money.of(payment.net_amount, currency(payment.currency_code)),
        reference=payment.number[:35],
        due_on=payment.value_date,
    )


def _own_reference(db: Session, done: PaidByBankV1) -> str:
    """A file gives every line one reference, and payables takes a reference
    once for each paying account: the payment's own number is added."""
    payment = db.get(SupplierPayment, done.source_id)
    if payment is None:
        return done.reference
    own = f" · {payment.number}"
    return f"{done.reference.strip()[: 255 - len(own)]}{own}"


def _paid(ctx: ListContext, done: PaidByBankV1) -> Sequence[Paid]:
    """The page's payment moves by its own command; the money is recorded and
    booked with that status."""
    from dotmac_payables.payments import paid_in_a_file

    record = partial(
        paid_by_bank_file,
        ctx,
        done.source_id,
        bank_reference=_own_reference(ctx.db, done),
        day=done.day,
        bank_account_id=done.bank_account_id,
        cash_account_ref=done.cash_account_ref,
        key=done.key.value,
    )
    return [Paid(*press) for press in paid_in_a_file(ctx, done.source_id, record)]


SUPPLIER_PAYMENTS = PaymentSource(
    source_kind=SOURCE_KIND,
    right="payables.supplier_payment.pay",
    waiting=_waiting,
    read=_read,
    paid=_paid,
)


class _Bank:
    """``payables.bank``."""

    def standing(
        self, db: Session, tenant_id: UUID, source_kind: str, source_id: UUID
    ) -> str | None:
        return payment_standing(db, tenant_id, source_kind, source_id)

    def claim(
        self, ctx: ListContext, source_kind: str, source_id: UUID, reference: str
    ) -> None:
        claim_by_hand(ctx, source_kind, source_id, reference)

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
        note_paid_out(
            ctx,
            source_kind,
            source_id,
            day=day,
            amount=amount,
            ledger_account=ledger_account,
            reference=reference,
            words=words,
            bank_account=chosen_account,
        )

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
        note_received(
            ctx,
            source_kind,
            source_id,
            day=day,
            amount=amount,
            reference=reference,
            words=words,
            bank_account_id=into,
        )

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
        release_by_hand(ctx, source_kind, source_id, reason, day=day, left=left)

    def account_paid_from(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        ledger_account: str,
        currency_code: str,
        chosen: str,
    ) -> UUID | None:
        return account_paid_from(db, tenant_id, ledger_account, currency_code, chosen)

    def accounts_to_choose(
        self, db: Session, tenant_id: UUID, ledger_account: str | None
    ) -> Sequence[Suggestion]:
        return accounts_to_choose(db, tenant_id, ledger_account)

    def left_choices(
        self,
        db: Session,
        tenant_id: UUID,
        source_kind: str,
        source_id: UUID,
        *,
        coming_in: bool = False,
    ) -> Sequence[Suggestion]:
        return left_choices(db, tenant_id, source_kind, source_id, coming_in=coming_in)

    def our_account(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> OurAccount | None:
        for row in list_bank_accounts(db, tenant_id=tenant_id):
            if row.id == account_id:
                return OurAccount(
                    active=row.status == "active",
                    our_money=row.holds == "our_money",
                    currency_code=row.currency_code,
                    ledger_account=row.cash_account_ref,
                )
        return None


module = ModuleManifest(
    code="payables_banking",
    version="0.1.0",
    joins=("payables", "banking"),
    effects=("none",),
    contributions=(
        Contribution(BANK, Partner("payables_banking", _Bank())),
        Contribution(PAYMENT_SOURCES, SUPPLIER_PAYMENTS),
    ),
)

__all__ = ["SUPPLIER_PAYMENTS", "module"]
