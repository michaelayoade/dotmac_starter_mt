"""A payment is reversed: payments, billing, accounting, subscriptions.

It never came in, so billing takes it back from what it paid for. VAT is not
played: no rule is set.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.money_commands import GiveMoneyBack
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios import roles
from tests.scenarios.books import BOOKS
from tests.scenarios.invoiced import company_details
from tests.scenarios.journey import Held, Step, play
from tests.scenarios.people import Cast
from tests.scenarios.selling import billing, buys_and_pays, money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _bounce(ctx: ListContext, held: Held, key: str) -> None:
    value = held.sent.setdefault(
        "bounce",
        GiveMoneyBack(
            settlement_id=UUID(held.ids["settlement"]),
            amount=money(),
            occurred_at=ctx.now,
            source_ref=f"scenario:{held.run}:bounced",
            reason="the payment did not arrive",
            actor_ref=ctx.actor_id,
            never_came_in=True,
        ),
    )
    billing(ctx, "billing.payment.bounce", value, key)


@pytest.mark.journey("J40")
def test_a_payment_is_reversed(world: World, cast: Cast) -> None:
    company_details(cast)
    back = Step(
        "bounce",
        ("billing_account",),
        _bounce,
        money=True,
        rights=roles.GIVE_BACK,
    )
    play(world, [BOOKS, *buys_and_pays(), back], answered={1, 2, 3, 4, 6, 9})
