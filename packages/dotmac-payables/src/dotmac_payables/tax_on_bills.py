"""The tax on a supplier's bill, and the tax register.

The bill says its own tax. The part that may be deducted is booked to the
line's tax account and put in the register in the same save; the rest is cost.
A taxed line says its tax code, or that its tax is not deductible. Tax on a
deferral account is held: not claimed, and not in the register, until released.
A bill in another currency is registered at its own rate. What the register would
refuse is said when the bill is handed in.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_currency, company_zone
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.rates import day_rate
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import match, service
from dotmac_payables.contracts import (
    CreateCreditNote,
    InvalidTransition,
    Refused,
)
from dotmac_payables.models import CreditNote, SupplierInvoice, SupplierInvoiceLine
from dotmac_payables.records import SupplierBill, SupplierBillLine
from dotmac_payables.with_tax import ChargedLine, TaxRefused, supplier_tax


def _deferred(ctx: ListContext) -> frozenset[str]:
    return frozenset(service._deferral_policies(ctx.db, ctx.tenant_id))


def _ref(line_id: UUID) -> str:
    return f"payables.supplier_bill_line:{line_id}"


def _given_account(db: Session, tenant_id: UUID, line: Any) -> bool:
    """Whether the order or the asset category says where the line is booked:
    goods received, stock or an asset."""
    return line.asset_category_id is not None or (
        match.line_account(db, tenant_id, line.order_line, None) is not None
    )


def _refuse_cost_tax(line: Any) -> None:
    raise Refused(
        f"Line {line.line}: tax that is not wholly deductible cannot be booked on "
        "goods or an asset yet, only on an expense line."
    )


def refuse_unsaid(db: Session, tenant_id: UUID, lines: Sequence[Any]) -> None:
    """A line with tax and no tax code would be in no register."""
    unsaid = [
        str(x.line)
        for x in lines
        if (x.tax or 0) > 0 and x.tax_code is None and not x.tax_not_deductible
    ]
    if unsaid:
        raise Refused(
            f"Say the tax code of line {', '.join(unsaid)}, or that its tax is "
            "not deductible."
        )
    for x in lines:
        if (
            (x.tax or 0) > 0
            and x.tax_not_deductible
            and _given_account(db, tenant_id, x)
        ):
            _refuse_cost_tax(x)


@contextmanager
def _in_words(number: int) -> Iterator[None]:
    """The tax module's refusal, as the bill's."""
    try:
        yield
    except TaxRefused as refused:
        raise Refused(f"Line {number}: {refused}.") from None


def _record(
    ctx: ListContext,
    *,
    source_ref: str,
    tax_code_id: UUID,
    day: date,
    code: str,
    base: Decimal,
    tax: Decimal,
    rate: Decimal,
    evidence: str,
    counterparty: str | None,
) -> Money:
    """One line into the register, in the company's money at the bill's rate."""
    ours = company_currency(ctx.db, ctx.tenant_id)
    money = currency(code if code == ours else ours)

    def said(amount: Decimal) -> Money:
        if code != ours:
            step = Decimal(1).scaleb(-money.minor_units)
            amount = (amount * rate).quantize(step, ROUND_HALF_UP)
        return Money.of(amount, money)

    return supplier_tax().record(
        ctx.db,
        tenant_id=ctx.tenant_id,
        charged=ChargedLine(
            source_ref=source_ref,
            tax_code_id=tax_code_id,
            day=day,
            base=said(base),
            tax=said(tax),
            evidence_ref=evidence,
            counterparty_ref=counterparty,
        ),
        now=ctx.now,
    )


def _likely_rate(ctx: ListContext, bill: Any) -> Decimal | None:
    """The rate the bill would be booked at today; none: booking will ask."""
    if bill.currency_code == company_currency(ctx.db, ctx.tenant_id):
        return Decimal(1)
    if bill.rate:
        return bill.rate
    try:
        found = day_rate(ctx.db, ctx.tenant_id, bill.currency_code, bill.billed_on)
    except ConflictError:
        return None
    return None if found is None else found.rate


def _would_be_taken(ctx: ListContext, number: int, **line: Any) -> None:
    """Asked of the register itself, and undone."""
    tried = ctx.db.begin_nested()
    try:
        with _in_words(number):
            _record(ctx, evidence="check", counterparty=None, **line)
    finally:
        tried.rollback()


def check_hand_in(ctx: ListContext, bill: Any, lines: Sequence[Any]) -> None:
    """Refused when the bill is handed in, not after everybody has voted."""
    rate = _likely_rate(ctx, bill)
    for line in lines:
        if not line.tax or line.tax <= 0:
            continue
        kept = said_on_line(ctx, line, bill.billed_on, bill.currency_code)
        # held tax says its code and no claim yet: it is checked here too, so
        # that the payment which claims it later is not what fails
        held = "tax_code_id" in kept and "deductible_tax" not in kept
        if not (held or kept.get("deductible_tax")) or rate is None:
            continue
        _would_be_taken(
            ctx,
            line.line,
            source_ref=f"payables.check:{line.id}",
            tax_code_id=line.tax_code,
            day=bill.billed_on,
            code=bill.currency_code,
            base=line.billed * line.unit_price,
            tax=line.tax,
            rate=rate,
        )


def said_on_line(ctx: ListContext, line: Any, day: date, code: str) -> dict[str, Any]:
    """What the booked line keeps about its tax: where it goes, and how much of
    it is claimed. ``deductible_tax`` stays unsaid for tax still deferred."""
    tax = line.tax or Decimal(0)
    kept: dict[str, Any] = {"tax_account_ref": line.tax_account}
    if tax <= 0:
        return kept
    if line.tax_not_deductible:
        if _given_account(ctx.db, ctx.tenant_id, line):
            _refuse_cost_tax(line)
        # cost, and never on a deferral account
        return {
            "tax_account_ref": line.expense_account,
            "tax_code_id": line.tax_code,
            "deductible_tax": Decimal(0),
        }
    with _in_words(line.line):
        found = supplier_tax().deductible(
            ctx.db,
            tenant_id=ctx.tenant_id,
            tax_code_id=line.tax_code,
            day=day,
            tax=Money.of(tax, currency(code)),
        )
        part = found.amount
    if part != tax and _given_account(ctx.db, ctx.tenant_id, line):
        _refuse_cost_tax(line)
    kept["tax_code_id"] = line.tax_code
    if line.tax_account in _deferred(ctx):
        if part != tax:
            raise Refused(
                "Tax that is only partly deductible cannot be deferred: use "
                "another tax account on the line."
            )
        return kept
    kept["deductible_tax"] = part
    return kept


def unsaid_held(number: int) -> InvalidTransition:
    return Refused(f"Say the tax code of line {number}.")


def register(ctx: ListContext, invoice: SupplierInvoice) -> None:
    """Each booked line's deductible tax, once, in the bill's own save. Held
    tax is only asked about."""
    held_on = _deferred(ctx)
    for line in service._invoice_lines(ctx.db, ctx.tenant_id, invoice.id):
        held = line.deductible_tax is None and line.tax_account_ref in held_on
        if held and line.tax_amount > 0 and line.tax_code_id is None:
            # it would move in the ledger and be in no register
            raise unsaid_held(line.line_number)
        if line.tax_code_id is None:
            continue
        if held:
            if line.tax_amount > 0:
                _would_be_taken(
                    ctx,
                    line.line_number,
                    source_ref=f"payables.check:{line.id}",
                    tax_code_id=line.tax_code_id,
                    day=invoice.invoice_date,
                    code=invoice.currency_code,
                    base=line.line_amount,
                    tax=line.tax_amount,
                    rate=invoice.exchange_rate,
                )
            continue
        if not line.deductible_tax:
            continue
        with _in_words(line.line_number):
            found = supplier_tax().deductible(
                ctx.db,
                tenant_id=ctx.tenant_id,
                tax_code_id=line.tax_code_id,
                day=invoice.invoice_date,
                tax=Money.of(line.tax_amount, currency(invoice.currency_code)),
            )
            now_part = found.amount
            if now_part != line.deductible_tax:
                raise Refused("the tax's rate changed: book the bill again")
            _record(
                ctx,
                source_ref=_ref(line.id),
                tax_code_id=line.tax_code_id,
                day=invoice.invoice_date,
                code=invoice.currency_code,
                base=line.line_amount,
                tax=line.tax_amount,
                rate=invoice.exchange_rate,
                evidence=invoice.number,
                counterparty=invoice.supplier_ref,
            )


def take_back(ctx: ListContext, invoice_id: UUID, day: date) -> None:
    """The bill is taken back whole: so is what it put in the register."""
    for line in service._invoice_lines(ctx.db, ctx.tenant_id, invoice_id):
        if not line.deductible_tax:
            continue  # `register` put nothing there
        supplier_tax().take_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            source_ref=_ref(line.id),
            day=day,
            now=ctx.now,
        )


def take_off_credit(
    ctx: ListContext, command: CreateCreditNote, lowers: Mapping[int, int]
) -> CreateCreditNote:
    """A supplier's credit takes its tax out of the register, part by part.

    ``lowers``: credit line number -> number of the bill line it lowers. The
    register answers the deductible share of the credit's own tax, and that
    figure is what is booked to the tax account; the rest comes off the cost.
    Returns the command with each taxed line saying so."""
    if not any(x.tax_amount > 0 for x in command.lines):
        return command
    if command.original_invoice_id is None:
        raise Refused(
            "A credit with tax that names no bill cannot be booked: make one "
            "credit for each bill."
        )
    billed = {
        x.line_number: x
        for x in service._invoice_lines(
            ctx.db, ctx.tenant_id, command.original_invoice_id
        )
    }
    if all(x.deductible_tax is None for x in billed.values()):
        return command  # nothing of this bill is in the register
    said = list(command.lines)
    #: bill line number -> the credit's lines lowering it, by their numbers
    of_bill: dict[int, list[int]] = {}
    for number, line in enumerate(command.lines, start=1):
        if line.tax_amount <= 0:
            continue
        of = billed.get(lowers.get(number, 0))
        if of is None:
            raise Refused(f"Line {number}: say which bill line it lowers.")
        if of.deductible_tax is not None:  # held, not claimed yet: its own road
            of_bill.setdefault(of.line_number, []).append(number)
    # the register is asked once for each bill line, with its lines added up
    for billed_number, numbers in of_bill.items():
        of = billed[billed_number]
        lines = [command.lines[n - 1] for n in numbers]
        part = Decimal(0)
        if of.deductible_tax:
            part = _taken_off(ctx, command, numbers[0], lines, of)
        shares = split_part(part, [x.tax_amount for x in lines], command.currency_code)
        for number, line, share in zip(numbers, lines, shares, strict=True):
            said[number - 1] = replace(
                line, tax_account_ref=of.tax_account_ref, deductible_tax=share
            )
    return replace(command, lines=tuple(said))


def split_part(part: Decimal, taxes: list[Decimal], code: str) -> list[Decimal]:
    """``part`` over the lines by their tax, exactly and none below nothing."""
    step = Decimal(1).scaleb(-currency(code).minor_units)
    total, seen, given = sum(taxes, Decimal(0)), Decimal(0), Decimal(0)
    shares = []
    for tax in taxes[:-1]:
        seen += tax
        upto = (part * seen / total).quantize(step, ROUND_HALF_UP)
        shares.append(upto - given)
        given = upto
    return [*shares, part - given]


def _taken_off(
    ctx: ListContext,
    command: CreateCreditNote,
    number: int,
    lines: list[Any],
    of: Any,
) -> Decimal:
    """In the credit's currency, what of these lines' tax leaves the tax account."""
    base = sum((x.quantity * x.unit_price for x in lines), Decimal(0))
    tax = sum((x.tax_amount for x in lines), Decimal(0))
    ours = company_currency(ctx.db, ctx.tenant_id)
    code = command.currency_code
    money = currency(ours)
    step = Decimal(1).scaleb(-money.minor_units)

    def said(amount: Decimal) -> Money:
        if code != ours:
            amount = amount * command.exchange_rate
        return Money.of(amount.quantize(step, ROUND_HALF_UP), money)

    with _in_words(number):
        found = supplier_tax().take_back_part(
            ctx.db,
            tenant_id=ctx.tenant_id,
            source_ref=_ref(of.id),
            once_ref=command.number,
            day=command.credit_date,
            base=said(base),
            tax=said(tax),
            now=ctx.now,
        )
        taken = found.amount
    if code != ours:
        taken = (taken / command.exchange_rate).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return min(taken, tax)


def credit_reversed(ctx: ListContext, credit_id: UUID, day: date) -> None:
    """What the reversed credit took out of the register counts again."""
    note = ctx.db.scalar(
        select(CreditNote).where(
            CreditNote.tenant_id == ctx.tenant_id, CreditNote.id == credit_id
        )
    )
    if note is None or note.original_invoice_id is None:
        return
    for of in service._invoice_lines(ctx.db, ctx.tenant_id, note.original_invoice_id):
        if not of.deductible_tax:
            continue  # `register` put nothing there
        supplier_tax().count_again(
            ctx.db,
            tenant_id=ctx.tenant_id,
            source_ref=_ref(of.id),
            once_ref=note.number,
            day=day,
            now=ctx.now,
        )


def _state(
    line: SupplierBillLine, booked: SupplierInvoiceLine | None, deferred: frozenset[str]
) -> tuple[str, str]:
    if booked is None:
        if line.tax_not_deductible:
            return "Not deductible: the tax is cost", "neutral"
        if line.tax_code is None:
            return "No tax code: say it, or that the tax is not deductible", "warning"
        if line.tax_account in deferred:
            return "Held, not claimed yet", "warning"
        return "Goes in the tax register when booked", "neutral"
    if booked.deductible_tax is None:
        if booked.tax_account_ref in deferred:
            return "Held: claimed as the bill is paid", "warning"
        return "Not in the tax register", "warning"
    if booked.deductible_tax == 0:
        return "Not deductible: the tax is cost", "neutral"
    if booked.deductible_tax < booked.tax_amount:
        return (
            f"In the tax register: {booked.deductible_tax:.2f}, the rest is cost",
            "positive",
        )
    return f"In the tax register: {booked.deductible_tax:.2f}", "positive"


def _found(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    bill = ctx.db.get(SupplierBill, UUID(record_id))
    if bill is None or bill.tenant_id != ctx.tenant_id:
        return []
    lines = ctx.db.scalars(
        select(SupplierBillLine)
        .where(
            SupplierBillLine.tenant_id == ctx.tenant_id,
            SupplierBillLine.bill == bill.id,
            SupplierBillLine.tax > 0,
        )
        .order_by(SupplierBillLine.line)
        .limit(limit)
        .offset(offset)
    ).all()
    invoice = ctx.db.scalar(
        select(SupplierInvoice.id).where(
            SupplierInvoice.tenant_id == ctx.tenant_id,
            SupplierInvoice.procurement_ref == f"supplier_bill:{bill.id}",
        )
    )
    # the booked lines stand in the bill's order
    booked = (
        {
            x.line_number: x
            for x in service._invoice_lines(ctx.db, ctx.tenant_id, invoice)
        }
        if invoice is not None
        else {}
    )
    numbers = {
        line_id: number
        for number, line_id in enumerate(
            ctx.db.scalars(
                select(SupplierBillLine.id)
                .where(
                    SupplierBillLine.tenant_id == ctx.tenant_id,
                    SupplierBillLine.bill == bill.id,
                )
                .order_by(SupplierBillLine.line)
            ),
            start=1,
        )
    }
    deferred = _deferred(ctx)
    when = datetime.combine(
        bill.billed_on, time(), tzinfo=company_zone(ctx.db, ctx.tenant_id)
    )
    out = []
    for line in lines:
        said, tone = _state(line, booked.get(numbers[line.id]), deferred)
        out.append(
            Entry(str(line.id), when, "", f"Line {line.line}: {said}", None, tone)
        )
    return out


TAX: Final = EntriesSection("tax", LocalizedText("payables.section.tax", "Tax"), _found)

__all__ = [
    "TAX",
    "check_hand_in",
    "credit_reversed",
    "refuse_unsaid",
    "register",
    "said_on_line",
    "take_back",
    "take_off_credit",
]
