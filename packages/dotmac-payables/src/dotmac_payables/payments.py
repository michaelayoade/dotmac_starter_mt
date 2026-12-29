"""Approve, pay, cancel and reverse a supplier payment typed on a page.

A payment is paid once: in a bank file, or by hand, and banking is told of the
second in the same save.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any
from uuid import UUID

from dotmac_banking import (
    Paid,
    left_choices,
    payment_standing,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Key,
    Locked,
    run_command,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import received, service, visits
from dotmac_payables.bank_questions import said_left
from dotmac_payables.bills import (
    SOURCE_KIND,
    _pay_recorded,
    advances_kept_off,
    reverse_payment,
)
from dotmac_payables.contracts import (
    CreateSupplierPayment,
    Refused,
    RefusedAmount,
    SupplierPaymentAllocationInput,
)
from dotmac_payables.manifest import module
from dotmac_payables.models import PaymentObligation, SupplierInvoice
from dotmac_payables.records import (
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
    advance_left,
)
from dotmac_payables.withholding import withholdings_for


def _lines(db: Session, tenant_id: UUID, sheet_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(SupplierPaymentSheetLine)
            .where(
                SupplierPaymentSheetLine.tenant_id == tenant_id,
                SupplierPaymentSheetLine.sheet == sheet_id,
            )
            .order_by(SupplierPaymentSheetLine.line)
        )
    )


def _also(
    db: Session, tenant_id: UUID, sheet_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {SupplierPaymentSheetLine: [x.id for x in _lines(db, tenant_id, sheet_id)]}


def _complete(locked: Locked, sheet: SupplierPaymentSheet) -> str | None:
    if not locked.all(SupplierPaymentSheetLine):
        return "Say which bills are paid."
    return None


PAYMENT_ACTIONS = actions_of(
    SupplierPaymentSheet,
    module=module,
    steps={
        "approve": Step(also=_also, blocked=_complete, person_only=True),
        # the bank's or provider's own report still records it
        "pay": Step(then=True, person_only=True, on_report=True),
        "cancel": Step(),
        "reverse": Step(person_only=True, then=True),
    },
)


def _sheet(ctx: ListContext, sheet_id: UUID) -> SupplierPaymentSheet:
    row = ctx.db.get(SupplierPaymentSheet, sheet_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise Refused("the payment was not found")
    return row


def _prepare(ctx: ListContext, sheet: SupplierPaymentSheet, key: str) -> None:
    """The payment itself: what is allocated, what tax is withheld, approved."""
    allocations: list[SupplierPaymentAllocationInput] = []
    base = Decimal(0)
    rates: set[Decimal] = set()
    # D-635: paid ahead and not yet taken off, for the bills of this payment
    ahead: dict[UUID, Decimal] = {}
    paying, owed = Decimal(0), Decimal(0)
    for line in _lines(ctx.db, ctx.tenant_id, sheet.id):
        invoice = ctx.db.scalar(
            select(SupplierInvoice).where(
                SupplierInvoice.tenant_id == ctx.tenant_id,
                SupplierInvoice.procurement_ref == f"supplier_bill:{line.bill}",
            )
        )
        if invoice is None:
            raise Refused("a line names a bill that is not booked")
        rates.add(invoice.exchange_rate)
        if kept_off := advances_kept_off(ctx.db, invoice):
            ahead.update({x.id: advance_left(x) for x in kept_off})
            paying += line.pay
            owed += sum(
                ctx.db.scalars(
                    select(PaymentObligation.outstanding_amount).where(
                        PaymentObligation.tenant_id == ctx.tenant_id,
                        PaymentObligation.invoice_id == invoice.id,
                    )
                ),
                Decimal(0),
            )
        left = line.pay
        for due in ctx.db.scalars(
            select(PaymentObligation)
            .where(
                PaymentObligation.tenant_id == ctx.tenant_id,
                PaymentObligation.invoice_id == invoice.id,
                PaymentObligation.outstanding_amount > 0,
            )
            .order_by(PaymentObligation.sequence)
        ):
            taken = min(left, due.outstanding_amount)
            if taken > 0:
                allocations.append(SupplierPaymentAllocationInput(due.id, taken))
                left -= taken
        if left > 0 or line.pay <= 0:
            raise RefusedAmount("a line pays more than the bill still owes")
        # tax is charged on the part before the supplier's tax
        base += visits.taxed_part(ctx.db, ctx.tenant_id, line.bill, invoice, line.pay)
    free = sum(ahead.values(), Decimal(0))
    if ahead and paying > owed - free:
        raise RefusedAmount(
            f"{free} was paid ahead and is not yet taken off: pay no more than "
            f"{max(owed - free, Decimal(0))} on these bills."
        )
    if len(rates) != 1:
        raise RefusedAmount("bills at different rates are paid separately")
    name = ctx.db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id == sheet.supplier
        )
    )
    if name is None:
        raise Refused("the supplier was not found")
    scope = TenantScope(ctx.tenant_id)
    payment = service.create_supplier_payment(
        ctx.db,
        scope=scope,
        command=CreateSupplierPayment(
            number=sheet.number,
            supplier_ref=str(sheet.supplier),
            supplier_name_snapshot=name,
            currency_code=sheet.currency_code,
            exchange_rate=rates.pop(),
            value_date=sheet.value_date,
            cash_account_ref=sheet.paid_from_account,
            payer_instrument_ref=sheet.paid_from,
            allocations=tuple(allocations),
            prepared_by=ctx.actor_id,
            # nothing left to tax: the sheet's payment kept it back already
            withholdings=()
            if base <= 0
            else withholdings_for(
                ctx.db,
                tenant_id=ctx.tenant_id,
                payment_number=sheet.number,
                supplier_ref=str(sheet.supplier),
                base=base.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                currency_code=sheet.currency_code,
                day=sheet.value_date,
                now=ctx.now,
            ),
        ),
        idempotency_key=f"{key}:create",
        idempotency_expires_at=None,
        prepared_at=ctx.now,
    )
    service.approve_supplier_payment(
        ctx.db,
        scope=scope,
        payment_id=payment.id,
        approval_reference=sheet.number,
        approved_by=ctx.actor_id,
        idempotency_key=f"{key}:approve",
        idempotency_expires_at=None,
        approved_at=ctx.now,
    )
    sheet.payment = str(payment.id)
    ctx.db.flush()


def _approve(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, PAYMENT_ACTIONS["approve"], Act(record_id), key)
        if answer.outcome == DONE:
            _prepare(ctx, _sheet(ctx, record_id), key.value)
    return answer


def _pay(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    sheet = _sheet(ctx, record_id)
    reference = (sheet.reference or "").strip()
    if not reference:
        raise Refused("say the bank reference on the payment first")
    if sheet.payment and (
        why := received.payment_held(ctx.db, ctx.tenant_id, UUID(sheet.payment))
    ):
        raise Refused(why)
    with conflict_savepoint(ctx.db):
        answer = run_command(
            ctx,
            PAYMENT_ACTIONS["pay"],
            Act(record_id),
            key,
            then=partial(
                _paid_by_hand,
                ctx,
                sheet,
                reference,
                key.value,
                str((values or {}).get("bank_account") or ""),
            ),
        )
    return answer


def _paid_by_hand(
    ctx: ListContext,
    sheet: SupplierPaymentSheet,
    reference: str,
    key: str,
    bank_account: str,
) -> None:
    payment_id = UUID(sheet.payment or "")
    _pay_recorded(
        ctx,
        payment_id,
        bank_reference=reference,
        key=key,
        bank_account=bank_account,
    )
    sheet.paid_by = "hand"
    ctx.db.flush()


def paid_in_a_file(
    ctx: ListContext, payment_id: UUID, record: Callable[[], None]
) -> Sequence[Paid]:
    """The bank confirmed a line: the page's payment says so too."""
    sheet = ctx.db.scalar(
        select(SupplierPaymentSheet).where(
            SupplierPaymentSheet.tenant_id == ctx.tenant_id,
            SupplierPaymentSheet.payment == str(payment_id),
        )
    )
    if sheet is None:
        raise Refused("this payment has no record to move")
    sheet.paid_by = "bank"
    ctx.db.flush()
    return [Paid(PAYMENT_ACTIONS["pay"], Act(sheet.id), record)]


def _cancel(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    sheet = _sheet(ctx, record_id)
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, PAYMENT_ACTIONS["cancel"], Act(record_id), key)
        if answer.outcome == DONE and sheet.payment:
            payment_id = UUID(sheet.payment)
            if payment_standing(ctx.db, ctx.tenant_id, SOURCE_KIND, payment_id):
                raise Refused("a bank file holds this payment")
            service._cancel_supplier_payment(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                payment_id=payment_id,
                reason=reason or "cancelled",
                cancelled_by=ctx.actor_id,
                idempotency_key=f"{key.value}:cancel",
                idempotency_expires_at=None,
                cancelled_at=ctx.now,
            )
    return answer


def _reverse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    sheet = _sheet(ctx, record_id)
    act = Act(record_id, reason=reason, day=day)
    asked = bool(
        sheet.payment
        and left_choices(ctx.db, ctx.tenant_id, SOURCE_KIND, UUID(sheet.payment))
    )
    left = said_left(values, asked)
    with conflict_savepoint(ctx.db):
        answer = run_command(
            ctx,
            PAYMENT_ACTIONS["reverse"],
            act,
            key,
            then=partial(
                reverse_payment,
                ctx,
                UUID(sheet.payment or ""),
                reason=reason,
                day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
                key=key.value,
                left=left,
            ),
        )
    return answer


carried_by(SupplierPaymentSheet, "approve", _approve)
carried_by(SupplierPaymentSheet, "pay", _pay)
carried_by(SupplierPaymentSheet, "cancel", _cancel)
carried_by(SupplierPaymentSheet, "reverse", _reverse)

__all__ = ["PAYMENT_ACTIONS", "paid_in_a_file"]
