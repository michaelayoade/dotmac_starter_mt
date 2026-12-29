"""A project's budget and what it has cost, read from whoever holds the money.

Nothing here is typed in or kept: each module that spends on a project says its
own total, under its own right. A module that isn't there says nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import (
    COSTS_POINT,
    HOURS_COST_PERMISSION,
    TimeStatus,
)
from dotmac_projects.definitions import BUDGET_READ, PROJECT_READ, TimeEntry
from dotmac_projects.models import Project


def _money(amount: Decimal, currency: str) -> str:
    return f"{currency} {amount:,.2f}"


#: ``(db, tenant_id, person, day) -> (rate, currency)``: what an hour of that
#: person's work cost on that day; None while no rate is set.
HourRate = Callable[[Session, UUID, UUID, date], "tuple[Decimal, str] | None"]
_rate: HourRate | None = None


def bind_rates(port: HourRate | None) -> None:
    global _rate
    _rate = port


def _priced(ctx: ListContext, project_id: UUID) -> tuple[dict[str, Decimal], Decimal]:
    """Approved hours times the rate of the day worked, one total per currency,
    and the hours left out because no rate is set. Where the application connects
    no rates, that is all of them."""
    totals: dict[str, Decimal] = {}
    unpriced = Decimal(0)
    for row in ctx.db.execute(
        select(TimeEntry.person_id, TimeEntry.worked_on, TimeEntry.hours).where(
            TimeEntry.tenant_id == ctx.tenant_id,
            TimeEntry.project_id == project_id,
            TimeEntry.status == TimeStatus.APPROVED.value,
        )
    ):
        found = (
            None
            if _rate is None
            else _rate(ctx.db, ctx.tenant_id, row.person_id, row.worked_on)
        )
        if found is None:
            unpriced += row.hours
            continue
        rate, currency = found
        totals[currency] = totals.get(currency, Decimal(0)) + row.hours * rate
    return {
        currency: amount.quantize(Decimal("0.01"), ROUND_HALF_UP)
        for currency, amount in totals.items()
    }, unpriced


class HoursCost:
    """An entry of ``projects.costs``: the project's own approved hours."""

    label: Final = "People's hours"
    right: Final = HOURS_COST_PERMISSION

    def totals(self, ctx: ListContext, project_id: UUID) -> list[tuple[str, Decimal]]:
        return sorted(_priced(ctx, project_id)[0].items())

    def note(self, ctx: ListContext, project_id: UUID) -> str:
        unpriced = _priced(ctx, project_id)[1]
        return f"No rate set for {unpriced:,.2f} hours, not counted" if unpriced else ""


def _left(
    budget: Decimal, currency: str, spent: dict[str, Decimal], unseen: list[str]
) -> str:
    """The budget less what was spent, never a figure that counts only part of
    it: a cost the reader may not see gives no figure, and money spent in another
    currency is said beside it."""
    if unseen:
        return f"Not shown, you don't see: {', '.join(sorted(unseen))}"
    said = _money(budget - spent.get(currency, Decimal(0)), currency)
    others = [
        _money(amount, code)
        for code, amount in sorted(spent.items())
        if code != currency and amount
    ]
    return f"{said}, without {', '.join(others)}" if others else said


def project_money(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    project = ctx.db.get(Project, UUID(record_id))
    if project is None or project.tenant_id != ctx.tenant_id:
        return []
    lines: list[Entry] = []
    spent: dict[str, Decimal] = {}
    unseen: list[str] = []
    for part in active_contributions(COSTS_POINT):
        source = part.target  # type: ignore[attr-defined]
        if not ctx.can(source.right):
            unseen.append(source.label)
            continue
        note = getattr(source, "note", None)
        if note is not None and (said := note(ctx, project.id)):
            lines.append(
                Entry(
                    f"{part.code}:note",  # type: ignore[attr-defined]
                    ctx.now,
                    source.label,
                    said,
                )
            )
        for currency, amount in source.totals(ctx, project.id):
            spent[currency] = spent.get(currency, Decimal(0)) + amount
            lines.append(
                Entry(
                    f"{part.code}:{currency}",  # type: ignore[attr-defined]
                    ctx.now,
                    source.label,
                    _money(amount, currency),
                )
            )
    if (
        ctx.can(BUDGET_READ)
        and project.budget_amount is not None
        and project.budget_currency
    ):
        currency = project.budget_currency
        lines.insert(
            0,
            Entry(
                "budget",
                ctx.now,
                "Budget",
                _money(project.budget_amount, currency),
            ),
        )
        lines.append(
            Entry(
                "left",
                ctx.now,
                "Left",
                _left(project.budget_amount, currency, spent, unseen),
            )
        )
    return lines[offset : offset + limit]


MONEY_SECTION = EntriesSection(
    "money",
    LocalizedText("projects.section.money", "Budget and cost"),
    project_money,
    read=PROJECT_READ,
)
