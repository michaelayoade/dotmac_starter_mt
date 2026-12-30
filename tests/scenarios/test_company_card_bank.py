"""A dollar card that is a bank account: its statement line is brought in with
what was charged, booked, and matched; the card's words hold the match. Written
new, not run.

| Step | Code |
|---|---|
| card account and its card | banking bank_account (owed on a card), cards.add_card |
| link switched on | card_settings.CARD_BANK_FEED |
| statement line | banking import_bank_statement |
| all at once refused for another currency | cards_banking_link._Feed.bring_in |
| one line with what was charged | record action bring_in_one |
| booked and matched | cards.add_lines, banking accept_match |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals.grants import KernelPeople
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_expenses import cards
from dotmac_expenses.card_settings import (
    CARD_BANK_FEED,
    CARD_RATE_ACCOUNT,
    CARD_WAITING_ACCOUNT,
)
from dotmac_expenses.models import CardLine, CompanyCard
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT, SETTINGS_DOMAIN
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CARD_KEEPER, of
from tests.scenarios.statement_file import statement_loaded

CHARGED = Decimal("150000.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _dollars(amount: str) -> Money:
    return Money.of(Decimal(amount), currency("USD"))


@pytest.mark.journey("E67")
def test_a_dollar_card_fed_by_its_bank_account(cast: Cast) -> None:
    at = company(
        cast,
        accounts={
            "card_waiting": "asset",
            "card_owed": "owed",
            "card_rate": "cost",
            "advances": "asset",
        },
        settings={
            "card_waiting": CARD_WAITING_ACCOUNT,
            "card_rate": CARD_RATE_ACCOUNT,
            "advances": ADVANCE_ACCOUNT,
        },
    )
    keeper = of(roles.TREASURY, roles.RECONCILER, CARD_KEEPER)
    with cast.staff("card keeper", keeper) as ctx:
        upsert_by_key(
            ctx.db,
            SETTINGS_DOMAIN,
            CARD_BANK_FEED.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
        given = {
            "currency_code": "USD",
            "cash_account_ref": at.accounts["card_owed"],
            "holds": "owed_on_a_card",
        }
        make(ctx, at.held, f"{at.key}:bank", "bank", "bank_account", given=given)
        bank = UUID(at.held.ids["bank"])
        card_id = cards.add_card(
            ctx.db,
            ctx.tenant_id,
            cards.NewCard(
                name=f"Fed card {at.held.run[:6]}",
                card_kind="pay_later",
                issuer="Bank",
                last_four="7777",
                currency_code="USD",
                starts_on=at.today,
                bank_account_id=bank,
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
        ).id
        cards.hand_out(ctx, card_id, at.me, at.today)
    statement_loaded(
        cast,
        bank,
        f"C-{at.held.run[:8]}",
        [(at.today, f"L-{at.held.run[:8]}", "Software", -_dollars("100.00").amount)],
        opening=_dollars("0.00").amount,
        closing=_dollars("100.00").amount,
    )
    with cast.staff("card keeper", keeper) as ctx:
        statement = ctx.db.scalars(
            select(BankStatement).where(BankStatement.account_id == bank)
        ).one()
        line_id = ctx.db.scalars(
            select(BankStatementLine.id).where(
                BankStatementLine.statement_id == statement.id
            )
        ).one()
    with pytest.raises(ConflictError), cast.staff("card keeper", keeper) as ctx:
        carry_out(ctx, CompanyCard, "bring_in", card_id, key=f"{at.key}:all")
    with cast.staff("card keeper", keeper) as ctx:
        carry_out(
            ctx,
            CompanyCard,
            "bring_in_one",
            card_id,
            key=f"{at.key}:one",
            values={"bank_line": str(line_id), "charged": str(CHARGED)},
        )
    with cast.staff("card keeper", keeper) as ctx:
        row = ctx.db.scalars(select(CardLine).where(CardLine.card_id == card_id)).one()
        assert (row.currency_code, row.booked_amount) == ("USD", CHARGED)
        assert ctx.db.get(BankStatementLine, line_id).is_matched
        assert balance(ctx, at.accounts["card_waiting"]) == CHARGED
        assert balance(ctx, at.accounts["card_owed"]) == -CHARGED
    # the same day, amount and words again: perhaps the same money twice
    statement_loaded(
        cast,
        bank,
        f"D-{at.held.run[:8]}",
        [(at.today, f"M-{at.held.run[:8]}", "Software", -_dollars("100.00").amount)],
        opening=_dollars("100.00").amount,
        closing=_dollars("200.00").amount,
    )
    with cast.staff("card keeper", keeper) as ctx:
        again = ctx.db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.external_ref == f"M-{at.held.run[:8]}"
            )
        ).one()
        assert again.check_state == "doubtful"
        doubtful = again.id
    # left out: there is nothing to bring in
    with pytest.raises(ConflictError), cast.staff("card keeper", keeper) as ctx:
        carry_out(
            ctx,
            CompanyCard,
            "bring_in_one",
            card_id,
            key=f"{at.key}:doubtful",
            values={"bank_line": str(doubtful), "charged": str(CHARGED)},
        )
