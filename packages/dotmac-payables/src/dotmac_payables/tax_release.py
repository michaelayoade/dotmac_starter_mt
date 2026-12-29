"""VAT a bill held until it was paid, put in the tax register as it is released.

A release moves the VAT in the books from the account it waits on to the
account it is claimed on. The register hears of it in the same save: once, on
the day of the release or the first day no filed return covers, at the rate and
the exchange rate of the bill. What is released for a bill is shared over its
lines on that account, to the cent. There are four: a payment, an advance taken
off a bill, a credit set against a bill, and (the other way) a credit note over
VAT already released. Nothing is held until a company says which account holds
it, so without that nothing here does anything.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_currency
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from sqlalchemy import select

from dotmac_payables import service
from dotmac_payables.contracts import (
    Refused,
)
from dotmac_payables.held_tax import held_by_line
from dotmac_payables.models import (
    CreditApplicationTaxRelease,
    CreditNote,
    CreditNoteTaxSplit,
    SupplierAdvanceTaxRelease,
    SupplierPaymentTaxRelease,
)
from dotmac_payables.tax_on_bills import _in_words, split_part, unsaid_held
from dotmac_payables.with_tax import (
    ChargedLine,
    Registered,
    supplier_tax,
    tax_runs,
)

#: The three rows that release: each has an id, a bill, an account, an amount.
_RELEASES = (
    SupplierPaymentTaxRelease,
    CreditApplicationTaxRelease,
    SupplierAdvanceTaxRelease,
)


def _ref(release_id: UUID, line_id: UUID) -> str:
    return f"payables.tax_release:{release_id}:{line_id}"


def _rounded(amount: Decimal, code: str) -> Decimal:
    step = Decimal(1).scaleb(-currency(code).minor_units)
    return amount.quantize(step, ROUND_HALF_UP)


def _held_lines(ctx: ListContext, invoice_id: UUID, account: str) -> list[Any]:
    return [
        x
        for x in service._invoice_lines(ctx.db, ctx.tenant_id, invoice_id)
        if x.tax_account_ref == account and x.deductible_tax is None
    ]


def hold(ctx: ListContext) -> None:
    """First in every save that may release held VAT, before its first booking:
    the order is then payables, tax, accounting, and filing, which holds its
    period and books on the VAT accounts, is waited for or waits. A company
    that holds no VAT holds nothing. Without Tax there is no period; whatever
    releases held VAT is then refused where it is claimed or taken back."""
    if service._deferral_policies(ctx.db, ctx.tenant_id) and tax_runs():
        supplier_tax().hold_periods(ctx.db, tenant_id=ctx.tenant_id)


def claim(ctx: ListContext, rows: Sequence[Any], *, day: date, evidence: str) -> None:
    """Release rows just written: their VAT is claimed, once."""
    if not rows:
        return
    ours = company_currency(ctx.db, ctx.tenant_id)
    money = currency(ours)
    for row in rows:
        invoice = service._invoice(ctx.db, ctx.tenant_id, row.invoice_id)
        lines = _held_lines(ctx, invoice.id, row.deferral_account_ref)
        if any(
            supplier_tax().registered(
                ctx.db, tenant_id=ctx.tenant_id, source_ref=_ref(row.id, x.id)
            )
            for x in lines
        ):
            continue
        position = next(
            p
            for p in service.invoice_deferred_tax_position(
                ctx.db, ctx.tenant_id, invoice.id
            )
            if p.deferral_account_ref == row.deferral_account_ref
        )
        # what waited before this release: the rows are written already
        waited = position.remaining + row.amount
        held = held_by_line(lines, position, waited, invoice.currency_code)
        total = sum((weight for _, weight, _ in held), Decimal(0))
        rate = Decimal(1) if invoice.currency_code == ours else invoice.exchange_rate
        shares = split_part(
            _rounded(row.amount * rate, ours), [x for _, _, x in held], ours
        )
        for (line, weight, _), share in zip(held, shares, strict=True):
            if share <= 0:
                continue
            if line.tax_code_id is None:
                raise unsaid_held(line.line_number)
            whole = _rounded(line.line_amount * rate, ours) * weight / line.tax_amount
            base = _rounded(whole * (1 - (waited - row.amount) / total), ours)
            base -= _rounded(whole * (1 - waited / total), ours)
            claimed_on = supplier_tax().held_unfiled_day(
                ctx.db,
                tenant_id=ctx.tenant_id,
                tax_code_id=line.tax_code_id,
                day=day,
            )
            with _in_words(line.line_number):
                part = supplier_tax().record(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    charged=ChargedLine(
                        source_ref=_ref(row.id, line.id),
                        tax_code_id=line.tax_code_id,
                        day=claimed_on,
                        rate_day=invoice.invoice_date,
                        base=Money.of(base, money),
                        tax=Money.of(share, money),
                        evidence_ref=evidence,
                        counterparty_ref=invoice.supplier_ref,
                        accepted=True,
                    ),
                    now=ctx.now,
                )
            if part.amount != share:
                raise Refused(
                    f"Line {line.line_number}: the rate of the bill's day no longer "
                    "lets all of its held VAT be claimed. Finance records it."
                )


def _registered(
    ctx: ListContext, rows: Sequence[Any]
) -> Iterator[tuple[str, Any, Registered]]:
    """Each line of each release that the register still holds something of."""
    for row in rows:
        for line in _held_lines(ctx, row.invoice_id, row.deferral_account_ref):
            ref = _ref(row.id, line.id)
            standing = supplier_tax().registered(
                ctx.db, tenant_id=ctx.tenant_id, source_ref=ref
            )
            if standing is not None and standing.tax.amount > 0:
                yield ref, line, standing


def take_back(ctx: ListContext, rows: Sequence[Any], *, day: date) -> None:
    """The releases are undone: what they claimed stops counting, on ``day`` or
    the first day after it that no filed return covers."""
    for ref, line, standing in list(_registered(ctx, rows)):
        supplier_tax().take_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            source_ref=ref,
            day=supplier_tax().held_unfiled_day(
                ctx.db,
                tenant_id=ctx.tenant_id,
                tax_code_id=line.tax_code_id,
                day=max(day, standing.day),
            ),
            now=ctx.now,
        )


def _releases_of(ctx: ListContext, invoice_id: UUID, account: str) -> list[Any]:
    """Every release of one bill on one account, the newest first."""
    rows: list[Any] = []
    for model in _RELEASES:
        rows += ctx.db.scalars(
            select(model).where(
                model.tenant_id == ctx.tenant_id,
                model.invoice_id == invoice_id,
                model.deferral_account_ref == account,
            )
        ).all()
    # an advance put back has a row of its own, which claimed nothing
    rows = [x for x in rows if not getattr(x, "reverses", False)]
    return sorted(rows, key=lambda x: (x.created_at, str(x.id)), reverse=True)


def lower(ctx: ListContext, credit_note_id: UUID, lowers: Mapping[int, int]) -> None:
    """A credit note over VAT already released takes it out of the register, on
    the credit's day. ``lowers``: credit line number -> the bill line it lowers;
    that line's claim goes first. Booked at the credit's rate, as the books do."""
    splits = ctx.db.scalars(
        select(CreditNoteTaxSplit)
        .where(
            CreditNoteTaxSplit.tenant_id == ctx.tenant_id,
            CreditNoteTaxSplit.credit_note_id == credit_note_id,
            CreditNoteTaxSplit.released_amount > 0,
        )
        .order_by(CreditNoteTaxSplit.line_number)
    ).all()
    if not splits:
        return
    note = ctx.db.get(CreditNote, credit_note_id)
    assert note is not None
    ours = company_currency(ctx.db, ctx.tenant_id)
    money = currency(ours)
    unit = Decimal(1).scaleb(-money.minor_units)
    rate = Decimal(1) if note.currency_code == ours else note.exchange_rate
    for split in splits:
        need = _rounded(split.released_amount * rate, ours)
        rows = _releases_of(ctx, split.invoice_id, split.deferral_account_ref)
        claims = list(_registered(ctx, rows))
        claims.sort(key=lambda x: x[1].line_number != lowers.get(split.line_number))
        for ref, line, standing in claims:
            tax = min(need, standing.tax.amount)
            if tax <= 0:
                break
            base = (
                standing.base.amount
                if tax == standing.tax.amount
                else _rounded(standing.base.amount * tax / standing.tax.amount, ours)
            )
            with _in_words(split.line_number):
                taken = supplier_tax().take_back_part(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    source_ref=ref,
                    once_ref=f"{note.number}:{split.line_number}",
                    day=supplier_tax().held_unfiled_day(
                        ctx.db,
                        tenant_id=ctx.tenant_id,
                        tax_code_id=line.tax_code_id,
                        day=max(note.credit_date, standing.day),
                    ),
                    base=Money.of(base, money),
                    tax=Money.of(tax, money),
                    now=ctx.now,
                )
            need -= taken.amount
        # a cent of rounding between two rates of exchange is no shortfall
        if need > unit * max(len(claims), 1):
            raise Refused(
                "Part of this VAT was claimed outside this tax register, so the "
                "register can't be lowered: Finance records this credit."
            )


def count_again(ctx: ListContext, credit_note_id: UUID, day: date) -> None:
    """The credit note is taken back: what ``lower`` took out of the register
    for it counts again, on ``day`` or the first day after it that no filed
    return covers."""
    splits = ctx.db.scalars(
        select(CreditNoteTaxSplit)
        .where(
            CreditNoteTaxSplit.tenant_id == ctx.tenant_id,
            CreditNoteTaxSplit.credit_note_id == credit_note_id,
            CreditNoteTaxSplit.released_amount > 0,
        )
        .order_by(CreditNoteTaxSplit.line_number)
    ).all()
    if not splits:
        return
    note = ctx.db.get(CreditNote, credit_note_id)
    assert note is not None
    for split in splits:
        for row in _releases_of(ctx, split.invoice_id, split.deferral_account_ref):
            for line in _held_lines(ctx, row.invoice_id, row.deferral_account_ref):
                ref = _ref(row.id, line.id)
                standing = supplier_tax().registered(
                    ctx.db, tenant_id=ctx.tenant_id, source_ref=ref
                )
                if standing is None or line.tax_code_id is None:
                    continue
                supplier_tax().count_again(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    source_ref=ref,
                    once_ref=f"{note.number}:{split.line_number}",
                    day=supplier_tax().held_unfiled_day(
                        ctx.db,
                        tenant_id=ctx.tenant_id,
                        tax_code_id=line.tax_code_id,
                        day=max(day, note.credit_date, standing.day),
                    ),
                    now=ctx.now,
                )


__all__ = ["claim", "count_again", "hold", "lower", "take_back"]
