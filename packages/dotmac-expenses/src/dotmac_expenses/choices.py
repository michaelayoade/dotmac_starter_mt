"""What a question offers, read when it is asked."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.role_rights import employed_people
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import select

from dotmac_expenses.contracts import InvalidLifecycle, ReceiptVerificationStatus
from dotmac_expenses.models import (
    AdvanceUse,
    CardLine,
    CashAdvance,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
)


def open_advances(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The claimant's paid advances in the claim's currency with money left."""
    from dotmac_expenses import money  # money's imports need the manifest

    claim = ctx.db.get(ExpenseClaim, record_id)
    if claim is None or claim.tenant_id != ctx.tenant_id:
        return []
    rows = ctx.db.scalars(
        select(CashAdvance)
        .where(
            CashAdvance.tenant_id == ctx.tenant_id,
            CashAdvance.person_party_id == claim.claimant_party_id,
            CashAdvance.currency_code == claim.currency_code,
            CashAdvance.status == "paid_out",
        )
        .order_by(CashAdvance.requested_on, CashAdvance.reference)
    )
    found = []
    for row in rows:
        left = money.advance_left(ctx.db, ctx.tenant_id, row)
        if left > 0:
            found.append(Suggestion(str(row.id), f"{row.reference}: {left} left"))
    return found


def live_uses(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The uses of an advance that stand."""
    rows = ctx.db.scalars(
        select(AdvanceUse)
        .where(
            AdvanceUse.tenant_id == ctx.tenant_id,
            AdvanceUse.advance_id == record_id,
            AdvanceUse.undone_on.is_(None),
        )
        .order_by(AdvanceUse.used_on, AdvanceUse.id)
    )
    return [
        Suggestion(str(row.id), f"{row.used_on}: {row.amount}, {row.reference}")
        for row in rows
    ]


def unchecked_receipts(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The claim's receipts nobody has checked yet."""
    rows = ctx.db.execute(
        select(ExpenseReceipt, ExpenseClaimLine.sequence)
        .join(
            ExpenseClaimLine,
            (ExpenseClaimLine.tenant_id == ExpenseReceipt.tenant_id)
            & (ExpenseClaimLine.id == ExpenseReceipt.claim_line_id),
        )
        .where(
            ExpenseReceipt.tenant_id == ctx.tenant_id,
            ExpenseClaimLine.claim_id == record_id,
            ExpenseReceipt.verification_status == ReceiptVerificationStatus.PENDING,
        )
        .order_by(ExpenseClaimLine.sequence, ExpenseReceipt.original_filename)
    )
    return [
        Suggestion(str(row.id), f"Line {sequence}: {row.original_filename}")
        for row, sequence in rows
    ]


def cash_accounts(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The bank and cash accounts this person may see in the ledger."""
    from dotmac_expenses import money  # money's imports need the manifest

    dataset = money.accounts_dataset()
    if dataset is None or not ctx.can(dataset.permission):
        return []
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
    return [
        Suggestion(str(key), name)
        for key, name in money.listed_accounts(ctx.db, ctx.tenant_id, viewer, cash=True)
    ]


# --- the bank -----------------------------------------------------------------


def bank_accounts(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Only where several bank accounts share a ledger account."""
    from dotmac_expenses import money

    return list(money.bank_accounts_to_choose(ctx.db, ctx.tenant_id))


def claim_money_left(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    from dotmac_expenses import money

    try:
        liability = money.liability_of(ctx.db, ctx.tenant_id, record_id)
    except InvalidLifecycle:  # not in the books: nothing was paid
        return []
    return list(
        money.left_question(ctx.db, ctx.tenant_id, money.CLAIM_SOURCE, liability.id)
    )


def advance_money_left(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    from dotmac_expenses import money

    return list(
        money.left_question(ctx.db, ctx.tenant_id, money.ADVANCE_SOURCE, record_id)
    )


def repayment_reached(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Offered where a standing repayment of this advance has a note at the
    bank; used only when the chosen one has."""
    from dotmac_expenses import money

    for use in live_uses(ctx, record_id):
        if money.reached_question(ctx.db, ctx.tenant_id, UUID(use.value)):
            return [
                Suggestion("yes", "Yes: it reached the bank"),
                Suggestion("no", "No: it never reached the bank"),
            ]
    return []


# --- company cards ------------------------------------------------------------


def people(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Who may hold a card: persons employed here, never a customer."""
    found = employed_people(ctx.db, ctx.tenant_id).order_by(Party.display_name)
    return [Suggestion(str(key), name) for key, name in ctx.db.execute(found)]


def categories(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    from dotmac_expenses.cards import card_categories  # it imports money

    allowed = card_categories(ctx.db, ctx.tenant_id)
    rows = ctx.db.scalars(
        select(ExpenseCategory)
        .where(
            ExpenseCategory.tenant_id == ctx.tenant_id,
            ExpenseCategory.is_active.is_(True),
        )
        .order_by(ExpenseCategory.name)
    )
    return [
        Suggestion(str(row.id), row.name)
        for row in rows
        if not allowed or row.code.upper() in allowed
    ]


def purchases(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Purchases of the same card, of this amount or more, a money-back line may
    answer."""
    back = ctx.db.get(CardLine, record_id)
    if back is None or back.tenant_id != ctx.tenant_id:
        return []
    rows = ctx.db.scalars(
        select(CardLine)
        .where(
            CardLine.tenant_id == ctx.tenant_id,
            CardLine.card_id == back.card_id,
            CardLine.direction == "out",
            CardLine.amount >= back.amount,
            CardLine.status.in_(("to_explain", "in_claim", "private")),
        )
        .order_by(CardLine.day.desc())
    )
    return [
        Suggestion(str(x.id), f"{x.day} {x.booked_amount:,.2f} {x.merchant}")
        for x in rows
    ]


def refund_parts(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Which part of the purchase came back, where it has more than one."""
    found = [
        Suggestion("unclaimed", "What nobody claimed"),
        Suggestion("private", "The holder's private spending"),
    ]
    held = [UUID(x.value) for x in purchases(ctx, record_id)]
    rows = ctx.db.execute(
        select(ExpenseClaimLine, ExpenseClaim)
        .join(ExpenseClaim, ExpenseClaim.id == ExpenseClaimLine.claim_id)
        .where(
            ExpenseClaim.tenant_id == ctx.tenant_id,
            ExpenseClaim.status == "approved",
            ExpenseClaimLine.card_line_id.in_(held),
        )
        .order_by(ExpenseClaim.reference, ExpenseClaimLine.sequence)
    )
    for item, claim in rows:
        said = f"{claim.reference}: {item.description} {item.approved_amount:,.2f}"
        found.append(Suggestion(str(item.id), said[:200]))
    return found


def twins(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Other lines of the card with the same day, amount and direction."""
    this = ctx.db.get(CardLine, record_id)
    if this is None or this.tenant_id != ctx.tenant_id:
        return []
    rows = ctx.db.scalars(
        select(CardLine)
        .where(
            CardLine.tenant_id == ctx.tenant_id,
            CardLine.card_id == this.card_id,
            CardLine.id != this.id,
            CardLine.day == this.day,
            CardLine.direction == this.direction,
            CardLine.amount == this.amount,
            CardLine.status.not_in(("double", "removed")),
        )
        .order_by(CardLine.created_at, CardLine.id)
    )
    return [
        Suggestion(str(x.id), f"{x.day} {x.booked_amount:,.2f} {x.words}"[:200])
        for x in rows
    ]


def private_debts(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The holder's private card spending still owed."""
    back = ctx.db.get(CardLine, record_id)
    if back is None or back.tenant_id != ctx.tenant_id:
        return []
    rows = ctx.db.scalars(
        select(CashAdvance)
        .where(
            CashAdvance.tenant_id == ctx.tenant_id,
            CashAdvance.kind == "private_card",
            CashAdvance.person_party_id == back.holder_party_id,
            CashAdvance.status == "paid_out",
        )
        .order_by(CashAdvance.requested_on, CashAdvance.reference)
    )
    return [Suggestion(str(x.id), f"{x.reference}: {x.purpose}") for x in rows]


def bank_money_back(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Money-back lines of the card's bank account, where banking is linked."""
    from dotmac_expenses.card_feed import feed_of

    feed = feed_of(ctx)
    if feed is None:
        return []
    return [Suggestion(str(key), name) for key, name in feed.money_back(ctx, record_id)]


def bank_spending(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Spending lines of the card's bank account not brought in yet."""
    from dotmac_expenses.card_feed import feed_of

    feed = feed_of(ctx)
    if feed is None:
        return []
    return [Suggestion(str(key), name) for key, name in feed.spending(ctx, record_id)]
