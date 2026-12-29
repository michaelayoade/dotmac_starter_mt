"""A card in another currency: the statement line is booked in that currency,
the claim in ours. The waiting account comes to nil in our money, the money
checks agree currency by currency, and it is never revalued. A second purchase
is given back at another rate and the difference is booked. Written new, not run.

| Step | Code |
|---|---|
| card added and handed out | cards.add_card, cards.hand_out |
| lines with what was charged in our money | cards.add_lines, cards._book_line |
| claimed, two approvals | cards.claim_line, booking_claims.book_approved_claim |
| refund of the other purchase | cards.refund, cards._difference |
| money totals | money_checks._WAITING against the ledger, check 9 |
| not revalued | cards._waiting_accounts, closing._revalued_accounts |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting import closing
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import approval, cards
from dotmac_expenses.card_settings import CARD_RATE_ACCOUNT, CARD_WAITING_ACCOUNT
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT, OWED_ACCOUNT
from dotmac_kernel.booking import unrevalued_accounts
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole

from tests.scenarios.expense_walking import company
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CARD_KEEPER, CLAIMANT
from tests.scenarios.test_expense_claim import receipted

DOLLARS = Decimal("100.00")
CHARGED, RETURNED = Decimal("150000.00"), Decimal("160000.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E67")
def test_a_dollar_card_nets_out_and_is_checked(cast: Cast) -> None:
    at = company(
        cast,
        accounts={
            "owed": "owed",
            "card_waiting": "asset",
            "card_owed": "owed",
            "card_rate": "cost",
            "advances": "asset",
        },
        settings={
            "owed": OWED_ACCOUNT,
            "card_waiting": CARD_WAITING_ACCOUNT,
            "card_rate": CARD_RATE_ACCOUNT,
            "advances": ADVANCE_ACCOUNT,
        },
    )
    waiting = at.accounts["card_waiting"]
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        card_id = cards.add_card(
            ctx.db,
            ctx.tenant_id,
            cards.NewCard(
                name=f"Dollar card {at.held.run[:6]}",
                card_kind="pay_later",
                issuer="Bank",
                last_four="7777",
                currency_code="USD",
                starts_on=at.today,
                account_id=UUID(at.accounts["card_owed"]),
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
        ).id
        cards.hand_out(ctx, card_id, at.me, at.today)

    def said(source: str, home: Decimal, direction: str = "out") -> cards.Said:
        return cards.Said(
            at.today,
            DOLLARS,
            direction,
            source=f"{at.key}:{source}",
            home_amount=home,
        )

    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        first, second, back = (
            line.id
            for line in cards.add_lines(
                ctx,
                card_id,
                [
                    said("a", CHARGED),
                    said("b", CHARGED),
                    said("c", RETURNED, "in"),
                ],
            )
        )
    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = cards.claim_line(
            ctx,
            first,
            category_id=UUID(at.held.ids["category"]),
            description="Software",
        ).claim_id
        receipted(ctx, claim_id, at.me)
        at.hand_in(ctx, claim_id)
    at.approve(cast, ExpenseClaim, claim_id, approval.CLAIM_PROCESS.code)
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        cards.refund(ctx, back, second)
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        assert balance(ctx, waiting) == 0
        assert balance(ctx, at.accounts["travel"]) == CHARGED
        assert balance(ctx, at.accounts["card_rate"]) == CHARGED - RETURNED
        assert waiting in unrevalued_accounts(ctx.db, ctx.tenant_id)
        # the card's account moves with the rate at month end; the waiting one not
        revalued = {str(x) for x in closing._revalued_accounts(ctx.db, ctx.tenant_id)}
        assert at.accounts["card_owed"] in revalued and waiting not in revalued
        assert_money_whole(ctx.db, ctx.tenant_id, expected={9})
