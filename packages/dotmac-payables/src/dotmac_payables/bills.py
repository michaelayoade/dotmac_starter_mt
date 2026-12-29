"""A bill and its payment, booked in the same save, and taken back whole.

Each function is one save: the caller's transaction. A closed month or a missing
account refuses all of it. Booking goes through ``dotmac_kernel.booking`` only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.booking import Entry, LedgerRefusal, Line, bound_ledger
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING, Money, currency
from dotmac_kernel.rates import document_rate
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import (
    grounds,
    match,
    references,
    service,
    tax_on_bills,
    tax_release,
)
from dotmac_payables.contracts import (
    AccountingConsequence,
    AccountingReceiptInput,
    ApplyCredit,
    CreateCreditNote,
    InvoiceStatus,
    PayableLineInput,
    Refused,
)
from dotmac_payables.models import (
    CreditNote,
    PaymentObligation,
    SupplierInvoice,
    SupplierInvoiceLine,
    SupplierPaymentAllocation,
)
from dotmac_payables.records import SupplierAdvance, SupplierAdvanceUse, advance_left
from dotmac_payables.with_bank import bank

#: What banking calls a supplier payment, in files and claims.
SOURCE_KIND = "payables.supplier_payment"


def _account(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise LedgerRefusal(f"{value!r} is not an account of the books.") from None


def _at_the_day_paid(
    ctx: ListContext,
    made: AccountingConsequence,
    payment_id: UUID,
    lines: tuple[Line, ...],
) -> tuple[Decimal, tuple[Line, ...]]:
    """A foreign payment is booked at the rate of the day it was paid. The lines
    that pay off the bills, what is owed and the tax released, say so, and the
    ledger books the difference of the two rates to currency gain and loss. The
    bills of one payment are all booked at one rate."""
    rate = document_rate(
        ctx.db,
        ctx.tenant_id,
        made.currency_code,
        made.posting_date,
        actor_id=ctx.actor_id,
        document=("supplier_payment", payment_id),
    )
    if rate is None:  # no rate module: the bills' rate is the only one known
        return made.exchange_rate, lines
    owed: dict[str, UUID] = {}
    for bill_id, account in ctx.db.execute(
        select(SupplierInvoice.id, SupplierInvoice.liability_account_ref)
        .join(PaymentObligation, PaymentObligation.invoice_id == SupplierInvoice.id)
        .join(
            SupplierPaymentAllocation,
            SupplierPaymentAllocation.obligation_id == PaymentObligation.id,
        )
        .where(
            SupplierPaymentAllocation.tenant_id == ctx.tenant_id,
            SupplierPaymentAllocation.payment_id == payment_id,
        )
        .order_by(SupplierInvoice.id)
    ):
        owed.setdefault(str(_account(account)), bill_id)
    if not owed:
        raise LedgerRefusal("The bills this payment pays are not found.")
    bill = next(iter(owed.values()))
    #: What is owed comes first, then the money, then tax released in pairs.
    paid = next(n for n, line in enumerate(lines) if line.credit > 0)
    tail = 2 * len(service._payment_tax_releases(ctx.db, ctx.tenant_id, payment_id))
    out = []
    for n, line in enumerate(lines):
        if n < paid:
            of = owed.get(str(line.account_id), bill)
        elif n >= len(lines) - tail:
            of = bill
        else:
            out.append(line)
            continue
        out.append(replace(line, settles=("payables", "supplier_invoice", of)))
    return rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING), tuple(out)


def _book(ctx: ListContext, made: AccountingConsequence, document_id: UUID) -> None:
    kind = made.source.document_kind
    lines = tuple(
        Line(_account(x.account_ref), debit=x.debit, credit=x.credit)
        for x in made.entries
    )
    rate = made.exchange_rate
    abroad = made.currency_code != company_currency(ctx.db, ctx.tenant_id)
    if kind == "supplier_payment" and abroad:
        rate, lines = _at_the_day_paid(ctx, made, document_id, lines)
    entry = Entry(
        day=made.posting_date,
        currency=made.currency_code,
        lines=lines,
        rate=None if rate == 1 else rate,
    )
    ledger = bound_ledger()
    if kind == "supplier_payment_reversal" and abroad:
        # exactly what was booked, its currency difference included
        reference = ledger.reverse(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner="payables",
            kind="supplier_payment",
            document_id=document_id,
            day=made.posting_date,
            reason=made.description,
            actor_id=ctx.actor_id,
        )
    else:
        reference = ledger.book(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner="payables",
            kind=kind,
            document_id=document_id,
            entry=entry,
            actor_id=ctx.actor_id,
        )
    service.record_accounting_receipt(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=AccountingReceiptInput(
            document_kind=kind,
            document_id=document_id,
            consequence_fingerprint=made.fingerprint,
            # kept by the ledger until accounting is switched on
            accounting_reference=reference or "kept",
            accounting_evidence_fingerprint=made.fingerprint,
        ),
        idempotency_key=f"book:{kind}:{document_id}",
        idempotency_expires_at=None,
        recorded_at=ctx.now,
    )


def approve_bill(
    ctx: ListContext,
    invoice_id: UUID,
    *,
    approval_reference: str,
    key: str,
    explanation: str = "",
    excess_approved: bool = False,
) -> SupplierInvoice:
    """Approve and book once; an advance paid on the same order comes off."""
    tax_release.hold(ctx)
    with conflict_savepoint(ctx.db):
        invoice = service.approve_invoice(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            invoice_id=invoice_id,
            approval_reference=approval_reference,
            approved_by=ctx.actor_id,
            idempotency_key=key,
            idempotency_expires_at=None,
            approved_at=ctx.now,
            explanation=explanation,
            excess_approved=excess_approved,
        )
        _book(
            ctx,
            service.build_invoice_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, invoice_id=invoice_id
            ),
            invoice_id,
        )
        tax_on_bills.register(ctx, invoice)
        _take_advances(ctx, invoice, key)
    return invoice


def _obligations(ctx: ListContext, invoice_id: UUID) -> list[PaymentObligation]:
    return list(
        ctx.db.scalars(
            select(PaymentObligation)
            .where(
                PaymentObligation.tenant_id == ctx.tenant_id,
                PaymentObligation.invoice_id == invoice_id,
            )
            .order_by(PaymentObligation.sequence)
        )
    )


def _advances_for(db: Session, invoice: SupplierInvoice) -> list[SupplierAdvance]:
    """The paid advances of this supplier on the orders of this bill."""
    orders = {
        str(x)
        for x in db.scalars(
            select(SupplierInvoiceLine.order_id).where(
                SupplierInvoiceLine.tenant_id == invoice.tenant_id,
                SupplierInvoiceLine.invoice_id == invoice.id,
                SupplierInvoiceLine.order_id.is_not(None),
            )
        )
    }
    if not orders:
        return []
    advances = db.scalars(
        select(SupplierAdvance)
        .where(
            SupplierAdvance.tenant_id == invoice.tenant_id,
            SupplierAdvance.status == "paid",
            SupplierAdvance.purchase_order.in_(orders),
            SupplierAdvance.currency_code == invoice.currency_code,
        )
        .order_by(SupplierAdvance.paid_on, SupplierAdvance.number)
    ).all()
    return [x for x in advances if str(x.supplier) == invoice.supplier_ref]


def _tax_waits(db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
    return any(
        position.remaining > 0
        for position in service.invoice_deferred_tax_position(db, tenant_id, invoice_id)
    )


def advances_kept_off(db: Session, invoice: SupplierInvoice) -> list[SupplierAdvance]:
    """D-635: what was paid ahead for a bill whose tax waits for payment and is
    not taken off it (booked before D-721, or put back by a person): money a
    payment of the bill must leave out."""
    if not _tax_waits(db, invoice.tenant_id, invoice.id):
        return []
    return [x for x in _advances_for(db, invoice) if advance_left(x) > 0]


def _take_advances(ctx: ListContext, invoice: SupplierInvoice, key: str) -> None:
    """D-155: what was paid ahead on an order comes off its bill by itself;
    where tax waits for payment, that releases it (D-721)."""
    for advance in _advances_for(ctx.db, invoice):
        for due in _obligations(ctx, invoice.id):
            free = advance_left(advance)
            amount = min(free, due.outstanding_amount)
            if amount <= 0:
                continue
            use = SupplierAdvanceUse(
                tenant_id=ctx.tenant_id,
                advance=advance.id,
                obligation=str(due.id),
                used_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
                currency_code=advance.currency_code,
                taken=amount,
            )
            ctx.db.add(use)
            ctx.db.flush()
            carry_out(
                ctx,
                SupplierAdvanceUse,
                "apply",
                use.id,
                key=Key("form", f"{key}:{use.id}"),
            )
            ctx.db.refresh(due)


def _pay_recorded(
    ctx: ListContext,
    payment_id: UUID,
    *,
    bank_reference: str,
    key: str,
    bank_account: str = "",
) -> None:
    """Paid by hand: banking is told first, so no bank file holds it too."""
    with conflict_savepoint(ctx.db):
        payment = service._payment(ctx.db, ctx.tenant_id, payment_id)
        own = bank().account_paid_from(
            ctx.db,
            ctx.tenant_id,
            ledger_account=payment.cash_account_ref,
            currency_code=payment.currency_code,
            chosen=bank_account,
        )
        bank().claim(ctx, SOURCE_KIND, payment_id, bank_reference)
        _record(
            ctx,
            payment_id,
            bank_reference=bank_reference,
            bank_account_id=own,
            key=key,
        )
        bank().note_paid(
            ctx,
            SOURCE_KIND,
            payment_id,
            day=payment.value_date,
            amount=Money.of(payment.net_amount, currency(payment.currency_code)),
            ledger_account=payment.cash_account_ref,
            reference=bank_reference,
            words=f"Supplier payment {payment.number}",
            chosen_account=bank_account,
        )


def paid_by_bank_file(
    ctx: ListContext,
    payment_id: UUID,
    *,
    bank_reference: str,
    day: date,
    bank_account_id: UUID,
    cash_account_ref: str | None,
    key: str,
) -> None:
    """A line of a bank file was paid. Banking already holds the claim."""
    _record(
        ctx,
        payment_id,
        bank_reference=bank_reference,
        bank_account_id=bank_account_id,
        key=key,
        bank_day=day,
        bank_cash_account_ref=cash_account_ref,
    )


def _record(
    ctx: ListContext,
    payment_id: UUID,
    *,
    bank_reference: str,
    bank_account_id: UUID | None,
    key: str,
    bank_day: date | None = None,
    bank_cash_account_ref: str | None = None,
) -> None:
    """The money left: record it and book it, once."""
    tax_release.hold(ctx)
    with conflict_savepoint(ctx.db):
        payment = service._payment(ctx.db, ctx.tenant_id, payment_id)
        taken = references.take(
            ctx.db,
            ctx.tenant_id,
            bank_reference,
            bank_account_id,
            instrument=payment.payer_instrument_ref,
        )
        service._record_supplier_payment(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            payment_id=payment_id,
            bank_reference=bank_reference,
            reference_key=taken,
            recorded_by=ctx.actor_id,
            idempotency_key=key,
            idempotency_expires_at=None,
            recorded_at=ctx.now,
            bank_day=bank_day,
            bank_cash_account_ref=bank_cash_account_ref,
        )
        _book(
            ctx,
            service.build_payment_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, payment_id=payment_id
            ),
            payment_id,
        )
        if released := service._payment_tax_releases(ctx.db, ctx.tenant_id, payment_id):
            tax_release.claim(
                ctx, released, day=payment.value_date, evidence=payment.number
            )


def reverse_payment(
    ctx: ListContext,
    payment_id: UUID,
    *,
    reason: str,
    day: date,
    key: str,
    left: bool | None = None,
) -> None:
    """What it settled is owed again, and the books say so."""
    tax_release.hold(ctx)
    with conflict_savepoint(ctx.db):
        service.reverse_supplier_payment(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            payment_id=payment_id,
            reason=reason,
            reversal_date=day,
            reversed_by=ctx.actor_id,
            idempotency_key=key,
            idempotency_expires_at=None,
            reversed_at=ctx.now,
        )
        _book(
            ctx,
            service.build_payment_reversal_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, payment_id=payment_id
            ),
            payment_id,
        )
        tax_release.take_back(
            ctx,
            service._payment_tax_releases(ctx.db, ctx.tenant_id, payment_id),
            day=day,
        )
        bank().release(ctx, SOURCE_KIND, payment_id, reason, day=day, left=left)


def _refuse_while_being_paid(ctx: ListContext, invoice_id: UUID) -> None:
    """A bill one of whose payments is in a bank file, or paid, stays."""
    payments = ctx.db.scalars(
        select(SupplierPaymentAllocation.payment_id)
        .join(
            PaymentObligation,
            PaymentObligation.id == SupplierPaymentAllocation.obligation_id,
        )
        .where(
            SupplierPaymentAllocation.tenant_id == ctx.tenant_id,
            PaymentObligation.invoice_id == invoice_id,
        )
    ).all()
    for payment_id in sorted(set(payments), key=str):
        if standing := bank().standing(ctx.db, ctx.tenant_id, SOURCE_KIND, payment_id):
            raise Refused(f"a payment of this bill is {standing}")


def _apply_credit(
    ctx: ListContext,
    credit_id: UUID,
    amounts: list[tuple[PaymentObligation, Decimal]],
    key: str,
) -> list[UUID]:
    """Set the credit against what is owed; deferred tax the application
    releases is booked with it."""
    tax_release.hold(ctx)
    scope = TenantScope(ctx.tenant_id)
    made = []
    for item, amount in amounts:
        applied = service.apply_credit_note(
            ctx.db,
            scope=scope,
            command=ApplyCredit(
                credit_note_id=credit_id,
                obligation_id=item.id,
                amount=amount,
                applied_by=ctx.actor_id,
            ),
            idempotency_key=f"{key}:apply:{item.id}",
            idempotency_expires_at=None,
            applied_at=ctx.now,
        )
        if released := service.credit_application_tax_releases(
            ctx.db, ctx.tenant_id, applied.id
        ):
            made_from = service.build_credit_application_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, application_id=applied.id
            )
            _book(ctx, made_from, applied.id)
            credit = ctx.db.get(CreditNote, credit_id)
            tax_release.claim(
                ctx, released, day=made_from.posting_date, evidence=credit.number
            )
        made.append(applied.id)
    return made


def _share(
    obligations: list[PaymentObligation], amount: Decimal
) -> list[tuple[PaymentObligation, Decimal]]:
    """``amount`` over what is still owed, the earliest due first."""
    out, left = [], amount
    for item in obligations:
        taken = min(left, Decimal(item.outstanding_amount))
        if taken > 0:
            out.append((item, taken))
            left -= taken
    return out


def apply_to_bill(
    ctx: ListContext, credit_id: UUID, invoice_id: UUID, amount: Decimal, *, key: str
) -> list[UUID]:
    """Set unused credit against one bill, never more than it still owes."""
    with conflict_savepoint(ctx.db):
        shares = _share(_obligations(ctx, invoice_id), amount)
        if sum((x for _, x in shares), Decimal(0)) != amount:
            raise Refused("that is more than this bill still owes")
        return _apply_credit(ctx, credit_id, shares, key)


def take_back_use(
    ctx: ListContext, application_ids: list[UUID], *, reason: str
) -> None:
    """What one use set against a bill is owed again. A credit booked nothing
    when it was set against the bill, so the books have nothing to undo."""
    with conflict_savepoint(ctx.db):
        for application_id in application_ids:
            service.take_back_application(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                application_id=application_id,
                reason=reason,
                actor_id=ctx.actor_id,
                reversed_at=ctx.now,
            )


def reverse_credit(
    ctx: ListContext, credit_id: UUID, *, reason: str, day: date
) -> None:
    """The credit and what it paid off are taken back, and the books say so."""
    tax_release.hold(ctx)
    with conflict_savepoint(ctx.db):
        service.reverse_credit_note(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            credit_note_id=credit_id,
            reason=reason,
            actor_id=ctx.actor_id,
            reversed_at=ctx.now,
            on=day,
        )
        tax_on_bills.credit_reversed(ctx, credit_id, day)
        tax_release.count_again(ctx, credit_id, day)
        bound_ledger().reverse(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner="payables",
            kind="credit_note",
            document_id=credit_id,
            day=day,
            reason=reason,
            actor_id=ctx.actor_id,
        )


def book_credit(
    ctx: ListContext,
    command: CreateCreditNote,
    *,
    key: str,
    lowers: Mapping[int, int] | None = None,
) -> UUID:
    """Approve and book a credit note, and set it against its bill as far as
    that is still owed."""
    tax_release.hold(ctx)
    scope = TenantScope(ctx.tenant_id)
    with conflict_savepoint(ctx.db):
        # the register and the note, or neither
        command = tax_on_bills.take_off_credit(ctx, command, lowers or {})
        credit = service.create_credit_note(
            ctx.db,
            scope=scope,
            command=command,
            idempotency_key=f"{key}:create",
            idempotency_expires_at=None,
            recorded_at=ctx.now,
        )
        service.submit_credit_note(
            ctx.db,
            scope=scope,
            credit_note_id=credit.id,
            submitted_by=ctx.actor_id,
            submitted_at=ctx.now,
        )
        service.approve_credit_note(
            ctx.db,
            scope=scope,
            credit_note_id=credit.id,
            approval_reference=command.number,
            approved_by=ctx.actor_id,
            idempotency_key=f"{key}:approve",
            idempotency_expires_at=None,
            approved_at=ctx.now,
        )
        _book(
            ctx,
            service.build_credit_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, credit_note_id=credit.id
            ),
            credit.id,
        )
        tax_release.lower(ctx, credit.id, lowers or {})
        if command.original_invoice_id is not None:
            owed = _obligations(ctx, command.original_invoice_id)
            _apply_credit(
                ctx, credit.id, _share(owed, Decimal(credit.total_amount)), key
            )
    return credit.id


def _undo_price_difference(ctx: ListContext, invoice_id: UUID, reason: str) -> None:
    if (books := match.price_books()) is None:
        return
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    names = frozenset(c.name for c, _ in books.undoing(ctx, invoice_id, reason, day))
    invoice = ctx.db.get(SupplierInvoice, invoice_id)
    assert invoice is not None
    kind, _, bill_id = str(invoice.procurement_ref or "").partition(":")
    if kind != "supplier_bill":  # no bill is pressed: Stock's own right
        books.unsettle(ctx, invoice_id, reason, day)
        return
    with grounds.pressed(UUID(bill_id), invoice_id, names):
        books.unsettle(ctx, invoice_id, reason, day)


def cancel_bill(ctx: ListContext, invoice_id: UUID, *, reason: str, key: str) -> None:
    """A draft or submitted bill is voided. An approved, unpaid one is taken back
    whole by a credit note of its own lines, so everything returns to zero."""
    tax_release.hold(ctx)
    scope = TenantScope(ctx.tenant_id)
    # what is owed before the bill, as a payment takes them
    ctx.db.scalars(
        select(PaymentObligation)
        .where(
            PaymentObligation.tenant_id == ctx.tenant_id,
            PaymentObligation.invoice_id == invoice_id,
        )
        .order_by(PaymentObligation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    invoice = ctx.db.get(SupplierInvoice, invoice_id, with_for_update=True)
    if invoice is None or invoice.tenant_id != ctx.tenant_id:
        raise Refused("the bill was not found")
    _refuse_while_being_paid(ctx, invoice_id)
    if invoice.status != InvoiceStatus.APPROVED:
        service.void_invoice(
            ctx.db,
            scope=scope,
            invoice_id=invoice_id,
            reason=reason,
            voided_at=ctx.now,
        )
        return
    due = _obligations(ctx, invoice_id)
    if any(x.outstanding_amount != x.original_amount for x in due):
        raise Refused("reverse what paid or settled this bill first")
    lines = ctx.db.scalars(
        select(SupplierInvoiceLine)
        .where(
            SupplierInvoiceLine.tenant_id == ctx.tenant_id,
            SupplierInvoiceLine.invoice_id == invoice_id,
        )
        .order_by(SupplierInvoiceLine.line_number)
    ).all()
    number = f"CN-{invoice.number}"[:50]
    with conflict_savepoint(ctx.db):
        credit = service.create_credit_note(
            ctx.db,
            scope=scope,
            command=CreateCreditNote(
                number=number,
                supplier_ref=invoice.supplier_ref,
                supplier_name_snapshot=invoice.supplier_name_snapshot,
                supplier_document_number=number,
                credit_date=company_day(ctx.db, ctx.tenant_id, ctx.now),
                currency_code=invoice.currency_code,
                exchange_rate=invoice.exchange_rate,
                liability_account_ref=invoice.liability_account_ref,
                lines=tuple(
                    PayableLineInput(
                        description=x.description,
                        quantity=x.quantity,
                        unit_price=x.unit_price,
                        posting_account_ref=x.posting_account_ref,
                        tax_amount=x.tax_amount,
                        tax_account_ref=x.tax_account_ref,
                        deductible_tax=x.deductible_tax,
                        dimension_refs=tuple((c, v) for c, v in x.dimension_refs),
                    )
                    for x in lines
                ),
                original_invoice_id=invoice_id,
            ),
            idempotency_key=key,
            idempotency_expires_at=None,
            recorded_at=ctx.now,
        )
        service.submit_credit_note(
            ctx.db,
            scope=scope,
            credit_note_id=credit.id,
            submitted_by=ctx.actor_id,
            submitted_at=ctx.now,
        )
        service.approve_credit_note(
            ctx.db,
            scope=scope,
            credit_note_id=credit.id,
            approval_reference=reason[:255],
            approved_by=ctx.actor_id,
            idempotency_key=f"{key}:approve",
            idempotency_expires_at=None,
            approved_at=ctx.now,
        )
        _book(
            ctx,
            service.build_credit_accounting_consequence(
                ctx.db, tenant_id=ctx.tenant_id, credit_note_id=credit.id
            ),
            credit.id,
        )
        tax_release.lower(ctx, credit.id, {})
        _apply_credit(
            ctx,
            credit.id,
            [(item, Decimal(item.original_amount)) for item in due],
            key,
        )
        tax_on_bills.take_back(ctx, invoice_id, credit.credit_date)
        _undo_price_difference(ctx, invoice_id, reason)
        invoice.reversed_at = ctx.now
        ctx.db.flush()


__all__ = [
    "apply_to_bill",
    "approve_bill",
    "book_credit",
    "cancel_bill",
    "reverse_credit",
    "reverse_payment",
    "take_back_use",
]
