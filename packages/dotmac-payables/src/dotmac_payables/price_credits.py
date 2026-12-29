"""What a typed credit does to prices, and what a return's credit may hold."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_payables import grounds, match
from dotmac_payables.contracts import (
    Refused,
)
from dotmac_payables.records import (
    CreditStatus,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
)

_CENT = Decimal("0.01")


def gate(ctx: ListContext, what: str, record: Any, lines: Sequence[Any]) -> None:
    if (books := match.price_books()) is not None:
        books.gate(ctx, what, record, lines)


def _amount(line: Any) -> Decimal:
    return (line.credited * line.unit_price).quantize(_CENT, rounding=ROUND_HALF_UP)


def _named(db: Session, tenant_id: UUID, line: Any) -> Any:
    found = db.get(SupplierBillLine, line.bill_line)
    if found is None or found.tenant_id != tenant_id:
        raise Refused("The bill line was not found.")
    return found


def credited_lines(ctx: ListContext, lines: Sequence[Any]) -> list[match.CreditedLine]:
    out = []
    for line in lines:
        if line.bill_line is None:
            continue
        named = _named(ctx.db, ctx.tenant_id, line)
        before = Decimal(0)
        if named.order_line:
            invoice = match.invoice_of_bill(ctx.db, ctx.tenant_id, named.bill)
            before = match.billed_before(
                ctx.db, ctx.tenant_id, UUID(str(named.order_line)), invoice
            )
        ways = line.asset_ways or ""
        out.append(match.CreditedLine(line.id, named, _amount(line), before, ways))
    return out


def _as_received(ctx: ListContext, credit: Any, lines: Sequence[Any]) -> None:
    """A return's credit clears the account the delivery sent back was booked
    on, which the company may have changed since."""
    books = match.price_books()
    if books is None:
        return
    said = books.return_accounts(ctx.db, ctx.tenant_id, credit.return_number)
    for line in lines:
        if line.bill_line is None:
            continue
        named = _named(ctx.db, ctx.tenant_id, line)
        if named.order_line and (found := said.get(UUID(str(named.order_line)))):
            line.expense_account = found
    ctx.db.flush()


def before_booking(ctx: ListContext, credit: Any, lines: Sequence[Any]) -> None:
    """Refuses what would leave a price wrong, and puts each line where it
    belongs, before anything is booked."""
    if credit.return_number:
        _within_return(ctx, credit, lines)
        _as_received(ctx, credit, lines)
        return
    books = match.price_books()
    received_not_billed = difference = None
    if books is not None:
        received_not_billed, difference = books.accounts(ctx.db, ctx.tenant_id)
    for line in lines:
        if line.bill_line is None:
            if received_not_billed and line.expense_account == received_not_billed:
                # goods not named: nothing would ever clear it there
                if not difference:
                    raise Refused(
                        "Name the bill line, or set the price difference account."
                    )
                line.expense_account = difference
            continue
        named = _named(ctx.db, ctx.tenant_id, line)
        bill = ctx.db.get(SupplierBill, named.bill)
        if named.bill != credit.bill or bill is None or bill.status != "booked":
            raise Refused(
                "The bill line must be of the booked bill this credit is against."
            )
        others = ctx.db.scalar(
            select(
                func.sum(SupplierCreditLine.credited * SupplierCreditLine.unit_price)
            )
            .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
            .where(
                SupplierCreditLine.tenant_id == ctx.tenant_id,
                SupplierCreditLine.bill_line == named.id,
                SupplierCredit.status == CreditStatus.BOOKED,
                SupplierCredit.id != credit.id,
            )
        )
        if _amount(line) + Decimal(others or 0) > named.billed * named.unit_price:
            raise Refused("That is more than the bill line charged.")
        line.expense_account = named.expense_account
    ctx.db.flush()
    gate(ctx, "credit", credit, credited_lines(ctx, lines))


def prepared(
    ctx: ListContext, credit: Any, lines: Sequence[Any], rate: Decimal
) -> match.Drafted:
    books = match.price_books()
    if books is not None and not credit.return_number:
        if found := credited_lines(ctx, lines):
            return books.prepare_credit(ctx, credit, found, rate)
    return match.Drafted()


def undoing(
    ctx: ListContext, credit: Any, *, reason: str, day: date
) -> tuple[tuple[Any, Any], ...]:
    books = match.price_books()
    if books is None or credit.return_number:
        return ()
    return books.undoing(ctx, credit.id, reason, day)


def after_booking(
    ctx: ListContext, credit: Any, lines: Sequence[Any], drafted: match.Drafted
) -> None:
    books = match.price_books()
    if books is not None and not credit.return_number:
        if found := credited_lines(ctx, lines):
            names = frozenset(command.name for command, _ in drafted.calls)
            with grounds.pressed(credit.id, credit.id, names):
                ways = books.credit(ctx, credit, found, drafted)
            for line in lines:
                line.asset_ways = ways.get(line.id)
            ctx.db.flush()


def before_reversal(ctx: ListContext, credit: Any, lines: Sequence[Any]) -> None:
    if not credit.return_number:
        gate(ctx, "credit_reverse", credit, credited_lines(ctx, lines))


def after_reversal(
    ctx: ListContext,
    credit: Any,
    lines: Sequence[Any],
    *,
    reason: str,
    day: date,
) -> None:
    books = match.price_books()
    if books is not None and not credit.return_number:
        if found := credited_lines(ctx, lines):
            names = frozenset(
                command.name
                for command, _ in books.undoing(ctx, credit.id, reason, day)
            )
            with grounds.pressed(credit.id, credit.id, names):
                books.uncredit(ctx, credit, found, reason, day)


def refuse_while_credited(ctx: ListContext, bill_lines: Sequence[Any]) -> None:
    """A bill whose lines a booked price credit names waits for that credit."""
    number = ctx.db.scalar(
        select(SupplierCredit.number)
        .join(SupplierCreditLine, SupplierCreditLine.credit == SupplierCredit.id)
        .where(
            SupplierCredit.tenant_id == ctx.tenant_id,
            SupplierCredit.status == CreditStatus.BOOKED,
            SupplierCreditLine.bill_line.in_([x.id for x in bill_lines]),
            SupplierCredit.return_number.is_(None),
        )
        .limit(1)
    )
    if number is not None:
        raise Refused(f"Reverse the price credit {number} first.")


def _within_return(ctx: ListContext, credit: Any, lines: Sequence[Any]) -> None:
    """All booked credits of one return together: never more than went back,
    and never above the price billed."""
    books = match.price_books()
    if books is None:
        return
    gone = books.returned(ctx.db, ctx.tenant_id, credit.return_number)
    rows = ctx.db.execute(
        select(SupplierCreditLine.credited, SupplierCreditLine.bill_line)
        .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
        .where(
            SupplierCredit.tenant_id == ctx.tenant_id,
            SupplierCredit.return_number == credit.return_number,
            SupplierCredit.status == CreditStatus.BOOKED,
            SupplierCredit.id != credit.id,
        )
    ).all()
    held = [(Decimal(q), bill_line) for q, bill_line in rows]
    for line in lines:
        if line.bill_line is not None:
            named = _named(ctx.db, ctx.tenant_id, line)
            if line.unit_price > named.unit_price:
                raise Refused("A return is credited at most at its price.")
        held.append((line.credited, line.bill_line))
    total = Decimal(0)
    per_line: dict[UUID, Decimal] = {}
    for quantity, bill_line in held:
        total += quantity
        if bill_line is None:
            continue
        named = ctx.db.get(SupplierBillLine, bill_line)
        if named is not None and named.order_line:
            key = UUID(str(named.order_line))
            per_line[key] = per_line.get(key, Decimal(0)) + quantity
    if total > sum(gone.values(), Decimal(0)) or any(
        quantity > gone.get(key, Decimal(0)) for key, quantity in per_line.items()
    ):
        raise Refused(
            f"The credits of return {credit.return_number} would be for more "
            "than went back."
        )


__all__ = [
    "after_booking",
    "after_reversal",
    "before_booking",
    "before_reversal",
    "credited_lines",
    "gate",
    "prepared",
    "refuse_while_credited",
    "undoing",
]
