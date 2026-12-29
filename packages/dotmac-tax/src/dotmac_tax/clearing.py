"""Filing a return moves its tax from input and output to "owed".

Booked in the save that files, from the return's own lines. A new version books
only the difference. In our favour it stands as money to receive, never as a
debt below nothing. With one control account for all roles it cancels out.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import Entry, LedgerRefusal, Line, bound_ledger
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax import books
from dotmac_tax.charged_signs import counts_the_other_way
from dotmac_tax.models import (
    StatutoryReportDefinition,
    TaxDetermination,
    TaxDeterminationSet,
    TaxFilingObligation,
    TaxReturn,
    TaxReturnLine,
)

_KIND = "return_clearing"


def _totals(db: Session, tenant_id: UUID, *wanted: Any) -> tuple[Decimal, ...]:
    """(output tax, recoverable input tax, withheld from others, other tax) of
    the filed lines."""
    rows = db.execute(
        select(
            TaxDeterminationSet.transaction_side,
            TaxDetermination.tax_amount,
            TaxDetermination.recoverable_amount,
            counts_the_other_way().label("less"),
        )
        .select_from(TaxReturnLine)
        .join(
            TaxReturn,
            (TaxReturn.tenant_id == TaxReturnLine.tenant_id)
            & (TaxReturn.id == TaxReturnLine.return_id),
        )
        .join(
            TaxDetermination,
            (TaxDetermination.tenant_id == TaxReturnLine.tenant_id)
            & (
                TaxDetermination.determination_set_id
                == TaxReturnLine.determination_set_id
            )
            & (TaxDetermination.tax_code_id == TaxReturnLine.tax_code_id),
        )
        .join(
            TaxDeterminationSet,
            (TaxDeterminationSet.tenant_id == TaxDetermination.tenant_id)
            & (TaxDeterminationSet.id == TaxDetermination.determination_set_id),
        )
        .where(TaxReturnLine.tenant_id == tenant_id, *wanted)
    ).all()

    def of(side: str, column: int = 1) -> Decimal:
        return sum(
            (-r[column] if r[3] else r[column] for r in rows if r[0] == side),
            Decimal(0),
        )

    return of("output"), of("input", 2), of("withholding"), of("liability")


def _net(sides: tuple[Decimal, ...]) -> Decimal:
    output, taken, withheld, other = (*sides, Decimal(0), Decimal(0))[:4]
    return output - taken + withheld + other


def entry_lines(
    before: tuple[Decimal, ...],
    added: tuple[Decimal, ...],
    layout_code: str,
    adjustment: Decimal = Decimal(0),
    to_receive: Decimal = Decimal(0),
) -> tuple[Line, ...]:
    """What ``added`` (output, input, withheld, other) and the return's
    ``adjustment`` change on top of ``before``. ``to_receive``: what earlier
    returns of this layout left to get back; a negative adjustment uses that
    first."""
    keys = ((books.RETURN_KEY, layout_code),)
    zero = Decimal(0)
    output, taken, withheld, other = (*added, zero, zero)[:4]
    net_before = _net(before)
    net_after = net_before + _net(added) + adjustment
    owed = max(net_after, zero) - max(net_before, zero)
    back = max(-net_after, zero) - max(-net_before, zero)
    used = min(max(-adjustment, zero), max(to_receive, zero))
    lines = []

    def one(role: str, debit: Decimal) -> None:
        """``debit`` below nothing is a credit."""
        if debit > 0:
            lines.append(Line(role=role, keys=keys, debit=debit))
        elif debit < 0:
            lines.append(Line(role=role, keys=keys, credit=-debit))

    one(books.TAX_OUTPUT, output)
    one(books.TAX_INPUT, -taken)
    one(books.TAX_WITHHELD, withheld)
    one(books.TAX_ACCRUED, other)
    one(books.TAX_ADJUSTMENT, adjustment + used)
    one(books.TAX_TO_RECEIVE, -used)
    one(books.TAX_OWED, -owed)
    one(books.TAX_TO_RECEIVE, back)
    return tuple(lines)


def standing_to_receive(db: Session, row: Any, without: UUID | None = None) -> Decimal:
    """What filed returns of the same layout, for earlier periods, left to get
    back and no later adjustment has used."""
    period = db.get(TaxFilingObligation, row.obligation_id)
    assert period is not None
    earlier = db.execute(
        select(TaxReturn)
        .join(TaxFilingObligation, TaxFilingObligation.id == TaxReturn.obligation_id)
        .where(
            TaxReturn.tenant_id == row.tenant_id,
            TaxReturn.status.in_(("filed", "accepted")),
            TaxFilingObligation.definition_id == period.definition_id,
            TaxFilingObligation.period_end < period.period_end,
        )
        .order_by(TaxFilingObligation.period_end, TaxReturn.filed_at)
    ).scalars()
    standing = Decimal(0)
    for one in (one for one in earlier if one.id != without):
        sides = _totals(db, row.tenant_id, TaxReturn.id == one.id)
        standing -= min(max(-one.adjustment_amount, Decimal(0)), standing)
        standing += max(-(_net(sides) + one.adjustment_amount), Decimal(0))
    return standing


def refuse_if_used_later(db: Session, row: Any) -> None:
    """A later return that used money ``row`` left to get back is rejected
    first."""
    period = db.get(TaxFilingObligation, row.obligation_id)
    assert period is not None
    later = db.execute(
        select(TaxReturn, TaxFilingObligation)
        .join(TaxFilingObligation, TaxFilingObligation.id == TaxReturn.obligation_id)
        .where(
            TaxReturn.tenant_id == row.tenant_id,
            TaxReturn.status.in_(("filed", "accepted")),
            TaxReturn.adjustment_amount < 0,
            TaxFilingObligation.definition_id == period.definition_id,
            TaxFilingObligation.period_end > period.period_end,
        )
        .order_by(TaxFilingObligation.period_end, TaxReturn.filed_at)
    ).all()
    for other, of in later:
        wanted = -other.adjustment_amount
        kept = min(wanted, standing_to_receive(db, other, without=row.id))
        if kept < min(wanted, standing_to_receive(db, other)):
            raise ConflictError(
                f"The return for {of.period_start} to {of.period_end} used money "
                "this one left to get back: reject that one first.",
                code="later_first",
            )


def book_at_filing(db: Session, row: Any, *, actor: str) -> None:
    """``row``: the return just filed. Its lines are those no earlier version
    of the period filed, so they are the difference."""
    try:
        ledger = bound_ledger()
    except LedgerRefusal:
        return  # an application without a ledger books nothing
    period = db.get(TaxFilingObligation, row.obligation_id)
    assert period is not None
    layout = db.get(StatutoryReportDefinition, period.definition_id)
    assert layout is not None
    tenant = row.tenant_id
    before = _totals(
        db,
        tenant,
        TaxReturn.obligation_id == row.obligation_id,
        TaxReturn.id != row.id,
    )
    added = _totals(db, tenant, TaxReturn.id == row.id)
    lines = entry_lines(
        before,
        added,
        layout.code,
        row.adjustment_amount,
        standing_to_receive(db, row),
    )
    if not lines:
        return
    try:
        ledger.book(
            db,
            tenant_id=tenant,
            owner=books.OWNER,
            kind=_KIND,
            document_id=row.id,
            entry=Entry(
                day=company_day(db, tenant, row.filed_at),
                currency=row.currency_code,
                lines=lines,
                # a filing day in a closed month is still the day it was filed
                may_post_later=True,
            ),
            actor_id=actor,
        )
    except LedgerRefusal as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def reverse_at_rejection(db: Session, row: Any, *, actor: str, day: date) -> None:
    """A rejected return holds no lines, so its clearing entry is taken back in
    the same save; the return made again books the whole of it once."""
    try:
        ledger = bound_ledger()
    except LedgerRefusal:
        return
    try:
        ledger.reverse(
            db,
            tenant_id=row.tenant_id,
            owner=books.OWNER,
            kind=_KIND,
            document_id=row.id,
            day=day,
            reason="The return was rejected.",
            actor_id=actor,
        )
    except LedgerRefusal as exc:
        raise ConflictError(str(exc), code="blocked") from exc


__all__ = [
    "book_at_filing",
    "entry_lines",
    "refuse_if_used_later",
    "reverse_at_rejection",
    "standing_to_receive",
]
