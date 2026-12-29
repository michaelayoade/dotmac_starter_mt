"""Expenses + Banking: a card's statement lines, read from the bank account that
holds them, become card lines, and each bank line is matched to a note of it so
that the account reconciles. Off until switched on."""

from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal
from typing import Final
from uuid import UUID

import dotmac_banking
from dotmac_banking import models as banking
from dotmac_kernel.commands import Key, lock_together, run_command
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_currency
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_expenses import cards, money, steps
from dotmac_expenses.card_feed import FEED_POINT, LINK
from dotmac_expenses.card_settings import CARD_BANK_FEED
from dotmac_expenses.contracts import InvalidCommand, InvalidLifecycle
from dotmac_expenses.models import CardLine, CompanyCard


def _source(line_id: UUID) -> str:
    return f"bank:{line_id}"


def _card(ctx: ListContext, card_id: UUID) -> CompanyCard:
    card = ctx.db.get(CompanyCard, card_id)
    if card is None or card.tenant_id != ctx.tenant_id:
        raise InvalidCommand("card not found")
    if card.bank_account_id is None:
        raise InvalidLifecycle("this card has no bank account: take in its statement")
    return card


def _words(row: banking.BankStatementLine) -> str:
    return cards.masked(
        f"{row.description} {row.reference or ''} {row.counterparty or ''}"
    )


def _says(card: CompanyCard, words: str) -> bool:
    """Its four digits standing alone: not a part of some longer number."""
    return re.search(rf"(?<!\d){card.last_four}(?!\d)", words) is not None


def _listed(row: banking.BankStatementLine) -> str:
    said = cards.masked(row.description or "")
    return f"{row.transaction_date} {row.amount:,.2f} {said}"[:200]


def _takes(card: CompanyCard, row: banking.BankStatementLine, shared: bool) -> bool:
    """The card's line: from its first day on, and where the account is not this
    card's alone, saying its digits. What can't be brought in stays bookable."""
    return row.transaction_date >= card.starts_on and (
        not shared or _says(card, _words(row))
    )


def _a_cards_line(
    db: Session,
    tenant_id: UUID,
    account: banking.BankAccount,
    row: banking.BankStatementLine,
) -> bool:
    """A company card is tied to this account and the line is one the card takes,
    whatever the link's switch says. On an account of our money only a line
    that says the card's digits."""
    tied = CompanyCard.bank_account_id == account.id
    try:
        tied = or_(tied, CompanyCard.account_id == UUID(account.cash_account_ref or ""))
    except ValueError:
        pass
    found = db.scalars(
        select(CompanyCard).where(CompanyCard.tenant_id == tenant_id, tied)
    ).all()
    shared = account.holds != "owed_on_a_card" or len(found) > 1
    return any(_takes(card, row, shared) for card in found)


def _waiting_lines(
    ctx: ListContext, card: CompanyCard, direction: str
) -> list[banking.BankStatementLine]:
    """The account's unmatched lines of this card not brought in yet. Where the
    account is not this card's alone, the words must say its last four digits."""
    account = ctx.db.get(banking.BankAccount, card.bank_account_id)
    if account is None or account.tenant_id != ctx.tenant_id:
        raise InvalidLifecycle("the card's bank account is not found")
    if account.currency_code != card.currency_code:
        raise InvalidLifecycle("the bank account is in another currency than the card")
    shared = getattr(account, "holds", "our_money") != "owed_on_a_card" or (
        ctx.db.scalar(
            select(func.count())
            .select_from(CompanyCard)
            .where(
                CompanyCard.tenant_id == ctx.tenant_id,
                CompanyCard.bank_account_id == card.bank_account_id,
            )
        )
        > 1
    )
    rows = ctx.db.scalars(
        select(banking.BankStatementLine)
        .join(
            banking.BankStatement,
            banking.BankStatement.id == banking.BankStatementLine.statement_id,
        )
        .where(
            banking.BankStatementLine.tenant_id == ctx.tenant_id,
            banking.BankStatement.account_id == account.id,
            banking.BankStatementLine.is_matched.is_(False),
            # a doubtful line waits for somebody to say it isn't double
            banking.BankStatementLine.check_state.not_in(("doubtful", "double")),
            banking.BankStatementLine.direction == direction,
            banking.BankStatementLine.transaction_date >= card.starts_on,
        )
        .order_by(
            banking.BankStatementLine.transaction_date,
            banking.BankStatementLine.line_number,
        )
    )
    taken = set(
        ctx.db.scalars(
            select(CardLine.source).where(
                CardLine.tenant_id == ctx.tenant_id, CardLine.source.like("bank:%")
            )
        )
    )
    found = []
    for row in rows:
        if _source(row.id) in taken or not _takes(card, row, shared):
            continue
        found.append(row)
    return found


_HELD: Final = "expenses.card_line:"
dotmac_banking.card_lines_booked_by(LINK, _a_cards_line)
dotmac_banking.keep_matches(
    _HELD,
    "A company card line holds this match: say 'Not of this card' on the line.",
)


class _Feed:
    #: What bringing a line in writes at the bank.
    writes = (
        banking.CashAccountObservation,
        banking.MatchDecision,
        banking.MatchAllocation,
        banking.BankStatement,
        banking.BankStatementLine,
    )

    def account(
        self, db: Session, tenant_id: UUID, bank_account_id: UUID
    ) -> tuple[str | None, str, str]:
        """(ledger account, what it holds, currency) of a bank account."""
        row = db.get(banking.BankAccount, bank_account_id)
        if row is None or row.tenant_id != tenant_id:
            raise InvalidCommand("the bank account is not found")
        return row.cash_account_ref, row.holds, row.currency_code

    def let_go(
        self,
        ctx: ListContext,
        line_id: UUID,
        bank_line_id: UUID,
        reason: str,
        pressed: list[steps.Step],
        then: Callable[[], None],
    ) -> None:
        """Take the match back and withdraw the note, in the card's save."""
        decision = ctx.db.scalar(
            select(banking.MatchDecision).where(
                banking.MatchDecision.tenant_id == ctx.tenant_id,
                banking.MatchDecision.statement_line_id == bank_line_id,
                banking.MatchDecision.reversed_at.is_(None),
            )
        )
        noted: list[UUID] = []
        if decision is not None:
            noted = list(
                ctx.db.scalars(
                    select(banking.MatchAllocation.observation_id).where(
                        banking.MatchAllocation.tenant_id == ctx.tenant_id,
                        banking.MatchAllocation.decision_id == decision.id,
                    )
                )
            )
        calls = (
            []
            if decision is None
            else dotmac_banking.locks_to_unmatch(decision.id, noted)
        )
        command, said = steps.command_of(ctx.db, pressed, then=True)
        lock_together(ctx, [*calls, (command, said, Key("form", "locks"))])
        if decision is not None:
            with dotmac_banking.releasing(f"{_HELD}{line_id}"):
                dotmac_banking.undo_match(
                    ctx,
                    decision.id,
                    reason=reason,
                    key=Key("form", f"{line_id}:unmatched"),
                )
                for found in noted:
                    dotmac_banking.withdraw_cash_observation(
                        ctx,
                        found,
                        reason=reason,
                        key=Key("form", f"{line_id}:withdrawn:{found}"),
                    )
        run_command(ctx, command, said, Key("form", f"{line_id}:removed"), then=then)

    def money_back(self, ctx: ListContext, card_id: UUID) -> list[tuple[UUID, str]]:
        card = ctx.db.get(CompanyCard, card_id)
        if card is None or card.bank_account_id is None:
            return []
        return [
            (x.id, _listed(x))
            for x in _waiting_lines(ctx, _card(ctx, card_id), "credit")
        ]

    def spending(self, ctx: ListContext, card_id: UUID) -> list[tuple[UUID, str]]:
        card = ctx.db.get(CompanyCard, card_id)
        if card is None or card.bank_account_id is None:
            return []
        return [
            (x.id, _listed(x))
            for x in _waiting_lines(ctx, _card(ctx, card_id), "debit")
        ]

    def bring_in(
        self,
        ctx: ListContext,
        card_id: UUID,
        chosen: UUID | None,
        charged: Decimal | None = None,
        direction: str = "debit",
    ) -> None:
        """Spending lines, all of them; a money-back line only when chosen, as
        money paid to the card company is a transfer and not a card line. A card
        in another currency takes one line at a time, with what was charged in
        the company's money."""
        money._allowed(ctx, cards.STATEMENT_RIGHT)
        card = _card(ctx, card_id)
        abroad = card.currency_code != company_currency(ctx.db, ctx.tenant_id)
        if abroad and (chosen is None or charged is None or charged <= 0):
            raise InvalidCommand(
                "bring this card's lines in one at a time, each with what the bank "
                "charged in the company's money"
            )
        lines = _waiting_lines(ctx, card, direction)
        if chosen is not None:
            lines = [x for x in lines if x.id == chosen]
        if not lines:
            raise InvalidCommand("there is no bank line to bring in")
        # every record of banking and the card before the first command
        calls = []
        for line in lines:
            calls += dotmac_banking.locks_to_match(card.bank_account_id, line.id)
        command, said = steps.command_of(
            ctx.db, [steps.kept(card, cards.STATEMENT_RIGHT)], then=True
        )
        lock_together(ctx, [*calls, (command, said, Key("form", "locks"))])
        made = cards.add_lines(
            ctx,
            card.id,
            [
                cards.Said(
                    day=x.transaction_date,
                    amount=x.amount,
                    direction="out" if x.direction == "debit" else "in",
                    source=_source(x.id),
                    words=cards.masked(x.description),
                    merchant=cards.masked(x.counterparty or ""),
                    reference=cards.masked(x.reference or ""),
                    home_amount=charged if abroad else None,
                )
                for x in lines
            ],
        )
        for line, card_line in zip(lines, made, strict=True):
            amount = Money.of(line.amount, currency(card.currency_code))
            ref = f"expenses.card_line:{card_line.id}"
            seen = dotmac_banking.record_cash_observation(
                ctx,
                dotmac_banking.CashObservationInput(
                    account_id=card.bank_account_id,
                    effective_on=line.transaction_date,
                    direction=dotmac_banking.StatementLineDirection(line.direction),
                    amount=amount,
                    source_ref=ref,
                    source_version="1",
                    evidence_ref=ref,
                    description="Company card line",
                    reference=cards.masked(line.reference or "") or None,
                ),
                key=Key("form", f"{card_line.id}:noted"),
            )
            dotmac_banking.accept_match(
                ctx,
                dotmac_banking.MatchInput(line.id, ((seen.record_id, amount),)),
                key=Key("form", f"{card_line.id}:matched"),
            )


module = ModuleManifest(
    code=LINK,
    version="1.0.0",
    joins=("expenses", "banking"),
    job_package="dotmac_expenses",
    # a brought-in line books money
    effects=("moves_money",),
    switch=CARD_BANK_FEED,
    contributions=(Contribution(FEED_POINT, Partner("banking", _Feed())),),
)
