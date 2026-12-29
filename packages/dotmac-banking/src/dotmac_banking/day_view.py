"""The day on a statement's page: what came in and went out, and where it ended."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry
from sqlalchemy import select

from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_banking.private_lines import statement_filter

NO_BALANCE = "no balance given"


def day_totals(lines: Sequence[Any]) -> tuple[int, Decimal, int, Decimal]:
    """Lines in and their sum, lines out and theirs."""
    into = [x.amount for x in lines if x.direction == "credit"]
    out = [x.amount for x in lines if x.direction == "debit"]
    return len(into), sum(into, Decimal(0)), len(out), sum(out, Decimal(0))


def day_balance(statements: Sequence[Any], day: Any, feed: str) -> str:
    """The balance a statement from the bank's file gives for the end of ``day``."""
    given = [
        s
        for s in statements
        if s.period_end == day
        and s.closing_balance is not None
        and not s.statement_ref.startswith(feed)
    ]
    if not given:
        return NO_BALANCE
    latest = max(given, key=lambda s: s.created_at)
    return f"balance at the end of the day {latest.closing_balance}"


def day_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """Each day of this statement, over all the account's lines of that day.
    A line received from the feed is a statement of its own, so its page lists
    the day's other lines too."""
    from dotmac_banking.commands import FEED_LINE

    statement = ctx.db.get(BankStatement, UUID(record_id))
    if statement is None or statement.tenant_id != ctx.tenant_id:
        return ()
    feed = statement.statement_ref.startswith(FEED_LINE)
    lines = ctx.db.scalars(
        select(BankStatementLine)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == ctx.tenant_id,
            BankStatement.account_id == statement.account_id,
            BankStatementLine.transaction_date >= statement.period_start,
            BankStatementLine.transaction_date <= statement.period_end,
            BankStatementLine.check_state.not_in(("doubtful", "double")),
            statement_filter(None),  # type: ignore[arg-type]
        )
        .order_by(BankStatementLine.transaction_date, BankStatementLine.created_at)
    ).all()
    statements = ctx.db.scalars(
        select(BankStatement).where(
            BankStatement.tenant_id == ctx.tenant_id,
            BankStatement.account_id == statement.account_id,
            BankStatement.period_end >= statement.period_start,
            BankStatement.period_end <= statement.period_end,
        )
    ).all()
    days: dict[Any, list[Any]] = {}
    for line in lines:
        days.setdefault(line.transaction_date, []).append(line)
    out = []
    for day, found in days.items():
        ins, in_sum, outs, out_sum = day_totals(found)
        out.append(
            Entry(
                day.isoformat(),
                statement.created_at,
                "",
                f"{day.isoformat()}: {ins} in {in_sum}, {outs} out {out_sum}, "
                f"{day_balance(statements, day, FEED_LINE)}",
            )
        )
        if feed:
            out.extend(
                Entry(
                    str(x.id),
                    x.created_at,
                    "",
                    f"{'In' if x.direction == 'credit' else 'Out'} {x.amount}: "
                    f"{x.description}",
                    badge="matched" if x.is_matched else "",
                )
                for x in found
            )
    return out[offset : offset + limit]


__all__ = ["NO_BALANCE", "day_balance", "day_section", "day_totals"]
