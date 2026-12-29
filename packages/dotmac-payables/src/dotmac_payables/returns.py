"""Goods sent back after they were billed: the supplier's credit note is drafted
in the same save as the return, and taken back with it. Booking it stays a
person's act."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.commands import Command
from dotmac_kernel.display import company_day
from dotmac_kernel.record_actions import Act
from sqlalchemy import func, select

from dotmac_payables import match
from dotmac_payables.actions import CREDIT_ACTIONS
from dotmac_payables.contracts import (
    InvoiceStatus,
    Refused,
)
from dotmac_payables.match import bound_goods
from dotmac_payables.models import SupplierInvoice, SupplierInvoiceLine
from dotmac_payables.records import (
    CreditStatus,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
)


def _bill_of(invoice: SupplierInvoice) -> UUID | None:
    mark, _, record = (invoice.procurement_ref or "").partition(":")
    return UUID(record) if mark == "supplier_bill" else None


def _bill_line(ctx: Any, bill: UUID | None, order_line: str) -> Any:
    if bill is None:
        return None
    return ctx.db.scalar(
        select(SupplierBillLine)
        .where(
            SupplierBillLine.tenant_id == ctx.tenant_id,
            SupplierBillLine.bill == bill,
            SupplierBillLine.order_line == UUID(str(order_line)),
        )
        .order_by(SupplierBillLine.line)
        .limit(1)
    )


def _already_of(db: Any, tenant_id: UUID, bill: UUID, order_line: UUID) -> Decimal:
    """What returns' credits, drafted or booked, already hold of a bill's
    pieces of this order line."""
    found = db.scalar(
        select(func.sum(SupplierCreditLine.credited))
        .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
        .join(SupplierBillLine, SupplierBillLine.id == SupplierCreditLine.bill_line)
        .where(
            SupplierCredit.tenant_id == tenant_id,
            SupplierCredit.return_number.is_not(None),
            SupplierCredit.status.in_((CreditStatus.DRAFT, CreditStatus.BOOKED)),
            SupplierBillLine.bill == bill,
            SupplierBillLine.order_line == order_line,
        )
    )
    return Decimal(found or 0)


def _already(ctx: Any, bill: UUID | None, order_line: UUID) -> Decimal:
    if bill is None:
        return Decimal(0)
    return _already_of(ctx.db, ctx.tenant_id, bill, order_line)


def returned_worth(
    db: Any,
    tenant_id: UUID,
    order_line: UUID,
    quantity: Decimal,
    price: Decimal,
    rated: bool = True,
) -> Decimal:
    """In company money, what the supplier's credit will take off for these
    pieces: the billed price at its bill's rate, newest bill first, and
    ``price`` for those no bill holds. ``rated`` false: in the bills' own
    currency, with ``price`` in it too."""
    left, worth = Decimal(quantity), Decimal(0)
    held = match.held_lines(
        db, tenant_id, SupplierInvoiceLine.order_line_id == order_line
    )
    taken_before: dict[UUID, Decimal] = {}
    for line in sorted(held, key=lambda x: x.created_at, reverse=True):
        invoice = db.get(SupplierInvoice, line.invoice_id)
        if left <= 0 or invoice is None or invoice.status != InvoiceStatus.APPROVED:
            continue
        used = Decimal(0)
        if (bill := _bill_of(invoice)) is not None:
            if bill not in taken_before:
                taken_before[bill] = _already_of(db, tenant_id, bill, order_line)
            used = min(taken_before[bill], line.quantity)
            taken_before[bill] -= used
        taken = min(left, line.quantity - used)
        left -= taken
        rate = invoice.exchange_rate if rated else Decimal(1)
        worth += taken * line.unit_price * rate
    return worth + left * price


def _returned(db: Any, tenant_id: UUID, order_line: UUID, *where: Any) -> Decimal:
    """Pieces of an order line on the credits of returns."""
    found = db.scalar(
        select(func.sum(SupplierCreditLine.credited))
        .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
        .join(SupplierBillLine, SupplierBillLine.id == SupplierCreditLine.bill_line)
        .where(
            SupplierCredit.tenant_id == tenant_id,
            SupplierCredit.return_number.is_not(None),
            SupplierBillLine.order_line == order_line,
            *where,
        )
    )
    return Decimal(found or 0)


def held_dearer(
    db: Any,
    tenant_id: UUID,
    order_line: UUID,
    return_number: str,
    coming: Decimal,
    received: Decimal,
    price: Decimal,
) -> bool:
    """Whether bills hold, at another price than ``price`` (the order's, in
    company money), pieces a cancelled return would bring back that did not
    leave at a bill's price: they would come in at ``price`` for good."""
    own = _returned(
        db, tenant_id, order_line, SupplierCredit.return_number == return_number
    )
    back = _returned(
        db,
        tenant_id,
        order_line,
        SupplierCredit.status.in_((CreditStatus.DRAFT, CreditStatus.BOOKED)),
    )
    held = match.held_lines(
        db, tenant_id, SupplierInvoiceLine.order_line_id == order_line
    )
    billed = sum((x.quantity for x in held), Decimal(0))
    ahead = billed - back - received
    exposed = min(coming - own, ahead)
    if exposed <= 0:
        return False
    parts = match.billed_parts(
        db, tenant_id, order_line, billed - ahead, exposed, price
    )
    cents = Decimal("0.000001")
    return any(at.quantize(cents) != price.quantize(cents) for _, at in parts or ())


def credit_from_return(
    ctx: Any, *, return_number: str, lines: Sequence[tuple[UUID, Decimal]]
) -> list[UUID]:
    """One draft credit per bill that billed what goes back, newest bill first,
    for a person to book. Nothing for goods no approved bill holds."""
    per_bill: dict[UUID, list[tuple[SupplierInvoiceLine, Decimal]]] = {}
    for order_line, back in lines:
        left = Decimal(back)
        held = match.held_lines(
            ctx.db, ctx.tenant_id, SupplierInvoiceLine.order_line_id == order_line
        )
        taken_before: dict[UUID | None, Decimal] = {}
        for line in sorted(held, key=lambda x: x.created_at, reverse=True):
            if left <= 0:
                break
            invoice = ctx.db.get(SupplierInvoice, line.invoice_id)
            if invoice is None or invoice.status != InvoiceStatus.APPROVED:
                continue
            of_bill = _bill_of(invoice)
            if of_bill not in taken_before:
                taken_before[of_bill] = _already(ctx, of_bill, order_line)
            used = min(taken_before[of_bill], line.quantity)
            taken_before[of_bill] -= used
            taken = min(left, line.quantity - used)
            if not taken:
                continue
            left -= taken
            per_bill.setdefault(invoice.id, []).append((line, taken))
    goods = bound_goods()
    kept = (
        goods(ctx.db, ctx.tenant_id, [line for line, _ in lines])
        if goods is not None
        else frozenset()
    )
    made = []
    for position, (invoice_id, parts) in enumerate(per_bill.items(), start=1):
        invoice = ctx.db.get(SupplierInvoice, invoice_id)
        assert invoice is not None
        try:
            supplier = UUID(invoice.supplier_ref)
        except ValueError:
            raise Refused(
                "the supplier of this bill is not a party: no credit can be drafted"
            ) from None
        bill = _bill_of(invoice)
        credit = SupplierCredit(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            supplier=supplier,
            supplier_number=f"{return_number}-{position}",
            credited_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
            bill=bill,
            currency_code=invoice.currency_code,
            rate=invoice.exchange_rate,
            liability_account=invoice.liability_account_ref,
            explanation=f"Goods returned, {return_number}",
            return_number=return_number,
        )
        ctx.db.add(credit)
        ctx.db.flush()
        for number, (line, taken) in enumerate(parts, start=1):
            billed = _bill_line(ctx, bill, str(line.order_line_id))
            tax = (line.tax_amount * taken / line.quantity).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            ctx.db.add(
                SupplierCreditLine(
                    id=uuid4(),
                    tenant_id=ctx.tenant_id,
                    credit=credit.id,
                    line=number,
                    description=line.description,
                    credited=taken,
                    unit_price=line.unit_price,
                    bill_line=None if billed is None else billed.id,
                    tax=tax,
                    expense_account=line.posting_account_ref,
                    tax_account=line.tax_account_ref,
                    # goods the store keeps are costed by the store
                    project_id=None
                    if billed is None or line.order_line_id in kept
                    else billed.project_id,
                    vehicle_id=None if billed is None else billed.vehicle_id,
                )
            )
        made.append(credit.id)
    ctx.db.flush()
    return made


def void_return_credits(
    ctx: Any, *, return_number: str, right: str
) -> list[tuple[Command, Act]]:
    """The return is reversed: the commands that cancel its draft credits, for the
    caller to run with its own. ``right`` is the reversal's: cancelling what the
    return drafted asks nothing more. A booked credit stops it."""
    credits = ctx.db.scalars(
        select(SupplierCredit).where(
            SupplierCredit.tenant_id == ctx.tenant_id,
            SupplierCredit.return_number == return_number,
        )
    ).all()
    if any(x.status == CreditStatus.BOOKED for x in credits):
        raise Refused("the credit note of this return is already booked")
    cancel = replace(CREDIT_ACTIONS["cancel"], permission=right)
    return [
        (cancel, Act(credit.id))
        for credit in credits
        if credit.status == CreditStatus.DRAFT
    ]


__all__ = ["credit_from_return", "void_return_credits"]
