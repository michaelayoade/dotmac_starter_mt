"""What waits about company cards: for a holder, their lines to explain or to
prove; for the card manager, lines nobody has explained in time, lines of
people who have left and cards nobody holds."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel import waiting
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import exists, func, or_, select

from dotmac_expenses.card_settings import CARD_EXPLAIN_DAYS, CARD_HOLDER_DAYS
from dotmac_expenses.cards import left_before, still_open
from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.models import (
    CardHolding,
    CardLine,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
)
from dotmac_expenses.proof import proven_sql

CARDS_WAITING: Final = "expenses.card_lines_late"
CARDS_UNHELD: Final = "expenses.cards_unheld"
MY_LINES_WAITING: Final = "expenses.my_card_lines"


def _manages(ctx: ListContext) -> bool:
    if ctx.actor_id is None:
        return False
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person = ctx.db.get(Party, UUID(ctx.actor_id))
    return bool(
        tenant is not None
        and person is not None
        and authorize_party(
            ctx.db, tenant=tenant, party=person, code="expenses.cards.manage"
        )
    )


def _today(ctx: ListContext) -> date:
    return company_day(ctx.db, ctx.tenant_id, ctx.now)


def _kind(
    code: str, label: str, list_code: str, filters: dict[str, str], count: int
) -> waiting.WaitingKind | None:
    if not count:
        return None
    return waiting.WaitingKind(
        code=code,
        label=label,
        list_code=list_code,
        filters=filters,
        count=min(count, waiting.LIMIT),
        more=count > waiting.LIMIT,
        oldest=None,
    )


def _late(ctx: ListContext) -> waiting.WaitingKind | None:
    if not _manages(ctx):
        return None
    today = _today(ctx)
    days = int(resolve(ctx.db, CARD_EXPLAIN_DAYS, tenant_id=ctx.tenant_id))
    due = CardLine.day <= today - timedelta(days=days)
    if gone := left_before(ctx.db, ctx.tenant_id, today):
        due = or_(due, CardLine.holder_party_id.in_(gone))
    count = ctx.db.scalar(
        select(func.count())
        .select_from(CardLine)
        .where(
            CardLine.tenant_id == ctx.tenant_id,
            still_open(),
            due,
        )
    )
    return _kind(
        CARDS_WAITING,
        "Card lines to settle: late, or of someone who left",
        "expenses.card_line",
        {},
        count or 0,
    )


def _unheld(ctx: ListContext) -> waiting.WaitingKind | None:
    if not _manages(ctx):
        return None
    today = _today(ctx)
    held = exists().where(
        CardHolding.tenant_id == CompanyCard.tenant_id,
        CardHolding.card_id == CompanyCard.id,
        func.coalesce(CardHolding.to_day, today) >= today,
    )
    count = ctx.db.scalar(
        select(func.count())
        .select_from(CompanyCard)
        .where(
            CompanyCard.tenant_id == ctx.tenant_id,
            CompanyCard.status == "active",
            ~held,
        )
    )
    return _kind(
        CARDS_UNHELD,
        "Cards in use that nobody holds",
        "expenses.company_card",
        {"status": "active"},
        count or 0,
    )


def _mine(ctx: ListContext) -> waiting.WaitingKind | None:
    """A holder's own lines: not explained, or explained on a draft claim that
    still lacks the receipt its category needs."""
    if ctx.actor_id is None:
        return None
    me = UUID(ctx.actor_id)
    days = int(resolve(ctx.db, CARD_HOLDER_DAYS, tenant_id=ctx.tenant_id))
    last = _today(ctx) - timedelta(days=days)
    mine = (
        CardLine.tenant_id == ctx.tenant_id,
        CardLine.holder_party_id == me,
        CardLine.day <= last,
    )
    to_explain = ctx.db.scalar(
        select(func.count())
        .select_from(CardLine)
        .where(*mine, CardLine.status == "to_explain", CardLine.direction == "out")
    )
    to_prove = ctx.db.scalar(
        select(func.count())
        .select_from(CardLine)
        .join(ExpenseClaimLine, ExpenseClaimLine.id == CardLine.claim_line_id)
        .join(ExpenseClaim, ExpenseClaim.id == ExpenseClaimLine.claim_id)
        .join(ExpenseCategory, ExpenseCategory.id == ExpenseClaimLine.category_id)
        .where(
            *mine,
            ExpenseClaim.status == ClaimStatus.DRAFT,
            ExpenseCategory.requires_receipt.is_(True),
            or_(
                ExpenseCategory.receipt_threshold.is_(None),
                ExpenseClaimLine.claimed_amount >= ExpenseCategory.receipt_threshold,
            ),
            ~proven_sql(),
        )
    )
    return _kind(
        MY_LINES_WAITING,
        "Your card lines to explain or prove (under My records)",
        "expenses.card_line",
        {},
        (to_explain or 0) + (to_prove or 0),
    )


waiting.install_waiting_source(CARDS_WAITING, _late)
waiting.install_waiting_source(CARDS_UNHELD, _unheld)
waiting.install_waiting_source(MY_LINES_WAITING, _mine)
