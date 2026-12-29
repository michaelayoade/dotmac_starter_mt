"""Approved supplier payments handed to the bank file (``banking.payment_sources``).

Banking claims a source as paid once, over all files; ``paid`` records the
payment and books it in the same save.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Any
from uuid import UUID

from dotmac_banking import (
    NotReadyV1,
    Paid,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
)
from dotmac_kernel.money import Money, currency
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import received, service
from dotmac_payables.bills import SOURCE_KIND, paid_by_bank_file
from dotmac_payables.contracts import SupplierPaymentStatus
from dotmac_payables.models import SupplierPayment
from dotmac_payables.records import SupplierBankAccount


def _waiting(db: Session, tenant_id: UUID) -> Sequence[UUID]:
    return list(
        db.scalars(
            select(SupplierPayment.id)
            .where(
                SupplierPayment.tenant_id == tenant_id,
                SupplierPayment.status == SupplierPaymentStatus.APPROVED,
                SupplierPayment.supplier_bank_account_id.is_not(None),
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
    if payment.supplier_bank_account_id is None:
        return NotReadyV1("there was no supplier bank account at approval")
    if service.account_changed(db, payment):
        return NotReadyV1("the supplier's bank account changed since approval")
    account = db.get(SupplierBankAccount, payment.supplier_bank_account_id)
    if account is None or not account.number_secret_sealed:
        return NotReadyV1("the supplier's account has no number")
    if why := received.payment_held(db, tenant_id, payment.id):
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


def _paid(ctx: Any, done: PaidByBankV1) -> Sequence[Paid]:
    """The page's payment moves by its own command; the money is recorded and
    booked with that status."""
    from dotmac_payables.payments import paid_in_a_file

    record = partial(
        paid_by_bank_file,
        ctx,
        done.source_id,
        bank_reference=_own_reference(ctx.db, done),
        day=done.day,
        cash_account_ref=done.cash_account_ref,
        key=done.key.value,
    )
    return paid_in_a_file(ctx, done.source_id, record)


SUPPLIER_PAYMENTS = PaymentSource(
    source_kind=SOURCE_KIND,
    right="payables.supplier_payment.pay",
    waiting=_waiting,
    read=_read,
    paid=_paid,
)

__all__ = ["SOURCE_KIND", "SUPPLIER_PAYMENTS"]
