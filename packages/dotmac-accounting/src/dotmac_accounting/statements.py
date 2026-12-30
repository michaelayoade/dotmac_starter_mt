"""Statements: laid out on a page as lines with account ranges, compared with the
period before and the same days a year earlier, and the cash flow.

A layout's basis says what a line counts: what moved in the period, what stands
at its end, or what moved cash. A line without accounts totals the lines above
it since the last total. No statement's shape is named in code.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting import reports
from dotmac_accounting.models import (
    Account,
    PostedLedgerLine,
    StatementLayout,
    StatementLayoutLine,
)
from dotmac_accounting.models import (
    StatementBasis as Basis,
)

ZERO = Decimal(0)


def _month_end(day: date) -> bool:
    return day.day == monthrange(day.year, day.month)[1]


def _months_back(day: date, months: int, *, to_end: bool) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    last = monthrange(year, month + 1)[1]
    return date(year, month + 1, last if to_end else min(day.day, last))


def previous(since: date | None, until: date) -> tuple[date | None, date]:
    """The period of the same length just before; whole months stay whole."""
    if since is None:
        return None, _months_back(until, 1, to_end=_month_end(until))
    if since.day == 1 and _month_end(until):
        months = (until.year - since.year) * 12 + until.month - since.month + 1
        return (
            _months_back(since, months, to_end=False),
            _months_back(until, months, to_end=True),
        )
    length = until - since + timedelta(days=1)
    return since - length, until - length


def year_before(since: date | None, until: date) -> tuple[date | None, date]:
    return (
        None if since is None else _months_back(since, 12, to_end=False),
        _months_back(until, 12, to_end=_month_end(until)),
    )


def cash_movements(
    db: Session, scope: TenantScope, *, since: date | None, until: date
) -> dict[UUID, Decimal]:
    """By account that is not cash: what it brought in (or, below nought, took
    out) in the journals that moved cash."""
    cash = select(Account.id).where(
        Account.tenant_id == scope.tenant_id, Account.is_cash.is_(True)
    )
    wanted = [
        PostedLedgerLine.tenant_id == scope.tenant_id,
        PostedLedgerLine.posting_date <= until,
        PostedLedgerLine.journal_id.in_(
            select(PostedLedgerLine.journal_id).where(
                PostedLedgerLine.tenant_id == scope.tenant_id,
                PostedLedgerLine.account_id.in_(cash),
            )
        ),
        PostedLedgerLine.account_id.not_in(cash),
    ]
    if since is not None:
        wanted.append(PostedLedgerLine.posting_date >= since)
    rows = db.execute(
        select(
            PostedLedgerLine.account_id,
            func.sum(PostedLedgerLine.credit) - func.sum(PostedLedgerLine.debit),
        )
        .where(*wanted)
        .group_by(PostedLedgerLine.account_id)
    )
    return {account_id: Decimal(amount) for account_id, amount in rows}


def _by_code(
    db: Session, scope: TenantScope, basis: str, since: date | None, until: date
) -> dict[str, Decimal]:
    """Debit less credit by account code; for cash, what each brought in."""
    if basis == Basis.CASH:
        moved = cash_movements(db, scope, since=since, until=until)
        codes = dict(
            db.execute(
                select(Account.id, Account.code).where(
                    Account.tenant_id == scope.tenant_id, Account.id.in_(moved)
                )
            ).all()
        )
        return {codes[account_id]: amount for account_id, amount in moved.items()}
    totals = reports.account_totals(
        db,
        scope,
        until=until,
        since=None if basis == Basis.BALANCE else since,
        closing_entries=basis == Basis.BALANCE,
    )
    return {total.code: total.net for total in totals}


def _share(of: Decimal | None, over: Decimal | None) -> Decimal | None:
    """``of`` as a percentage of ``over``; nothing where there is none."""
    if of is None or not over:
        return None
    return (of * 100 / over).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def laid_out(
    lines: Iterable[Any], figures: list[Mapping[str, Decimal]]
) -> list[tuple[str, list[Decimal | None]]]:
    """Each line's label with one amount per set of figures. A percentage line
    is out of every total: it is not money."""
    out: list[tuple[str, list[Decimal | None]]] = []
    at: dict[int, list[Decimal]] = {}
    running = [ZERO] * len(figures)
    for line in lines:
        if line.ratio_of is not None and line.ratio_over is not None:
            nothing: list[Decimal | None] = [None] * len(figures)
            pairs = zip(
                at.get(line.ratio_of, nothing),
                at.get(line.ratio_over, nothing),
                strict=True,
            )
            out.append((line.label, [_share(of, over) for of, over in pairs]))
            continue
        if not line.from_code:
            amounts = running
            running = [ZERO] * len(figures)
        else:
            upto = line.to_code or line.from_code
            sign = -1 if line.reverse_sign else 1
            amounts = [
                sign
                * sum(
                    (v for c, v in found.items() if line.from_code <= c <= upto),
                    ZERO,
                )
                for found in figures
            ]
            running = [a + b for a, b in zip(running, amounts, strict=True)]
        at[line.position] = amounts
        out.append((line.label, list(amounts)))
    return out


def months(since: date, until: date) -> list[tuple[date, date]]:
    """The period cut into its months; the ends stay where they were asked."""
    out = []
    first = since
    while first <= until:
        last = first.replace(day=monthrange(first.year, first.month)[1])
        out.append((first, min(last, until)))
        first = last + timedelta(days=1)
    return out


def _lines_of(db: Session, layout: StatementLayout) -> list[StatementLayoutLine]:
    return list(
        db.scalars(
            select(StatementLayoutLine)
            .where(
                StatementLayoutLine.tenant_id == layout.tenant_id,
                StatementLayoutLine.layout_id == layout.id,
                StatementLayoutLine.is_active.is_(True),
            )
            .order_by(StatementLayoutLine.position)
        )
    )


def _spans(
    db: Session, scope: TenantScope, basis: str, since: date | None, until: date
) -> list[dict[str, Decimal]]:
    """The period, the one before, a year before and, for what stands at the end,
    what stood before the period began."""
    spans = [(since, until), previous(since, until), year_before(since, until)]
    found = [_by_code(db, scope, basis, *span) for span in spans]
    if basis == Basis.BALANCE:
        found.append(
            {}
            if since is None
            else _by_code(db, scope, basis, None, since - timedelta(days=1))
        )
    return found


def statement_rows(
    db: Session, scope: TenantScope, *, since: date | None, until: date
) -> Iterable[Mapping[str, object]]:
    for layout in db.scalars(
        select(StatementLayout)
        .where(StatementLayout.tenant_id == scope.tenant_id)
        .order_by(StatementLayout.pack, StatementLayout.code)
    ):
        lines = _lines_of(db, layout)
        blank = {
            "pack": layout.pack,
            "layout": layout.name,
            "month": "",
            "opening": None,
            "change": None,
            "previous": None,
            "last_year": None,
        }
        if layout.by_month and since is not None:
            for first, last in months(since, until):
                figures = [_by_code(db, scope, layout.basis, first, last)]
                for label, (amount,) in laid_out(lines, figures):
                    yield {
                        **blank,
                        "line": label,
                        "month": f"{first:%Y-%m}",
                        "amount": amount,
                    }
            continue
        figures = _spans(db, scope, layout.basis, since, until)
        for label, (amount, before, last_year, *start) in laid_out(lines, figures):
            yield {
                **blank,
                "line": label,
                "opening": start[0] if start else None,
                "change": (
                    None
                    if not start or amount is None or start[0] is None
                    else amount - start[0]
                ),
                "amount": amount,
                "previous": before,
                "last_year": last_year,
            }


def cash_flow_rows(
    db: Session, scope: TenantScope, *, since: date | None, until: date
) -> Iterable[Mapping[str, object]]:
    """Opening cash, what each account brought in or took out, closing cash."""
    spans = ((since, until), previous(since, until), year_before(since, until))
    moved = [cash_movements(db, scope, since=a, until=b) for a, b in spans]

    def standing(day: date | None) -> Decimal:
        if day is None:
            return ZERO
        return sum(
            (t.net for t in reports.account_totals(db, scope, until=day) if t.is_cash),
            ZERO,
        )

    def row(label: str, amounts: list[Decimal]) -> Mapping[str, object]:
        return {
            "line": label,
            "amount": amounts[0],
            "previous": amounts[1],
            "last_year": amounts[2],
        }

    yield row(
        "Opening cash",
        [standing(None if a is None else a - timedelta(days=1)) for a, _ in spans],
    )
    accounts = db.execute(
        select(Account.id, Account.code, Account.name)
        .where(
            Account.tenant_id == scope.tenant_id,
            Account.id.in_(sorted({key for found in moved for key in found})),
        )
        .order_by(Account.code)
    ).all()
    for account_id, code, name in accounts:
        yield row(f"{code} {name}", [found.get(account_id, ZERO) for found in moved])
    yield row("Closing cash", [standing(b) for _, b in spans])


__all__ = [
    "cash_flow_rows",
    "cash_movements",
    "laid_out",
    "months",
    "previous",
    "statement_rows",
    "year_before",
]
