"""A subscription is cancelled: subscriptions, billing, payments, accounting.

Charged by the run with charging switched on. Once it has ended, the run a month
later asks nothing more and makes no invoice. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_subscriptions.models import SubscriptionContract
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges
from tests.scenarios.journey import Held, act
from tests.scenarios.people import Cast, balance
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _end(ctx: ListContext, held: Held, key: str) -> None:
    act(
        ctx,
        held,
        key,
        "subscription",
        "subscription",
        "end",
        values={"why": "Leaving"},
    )


@pytest.mark.journey("J8")
def test_a_subscription_is_cancelled(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    with cast.staff("books", roles.of(roles.BOOKKEEPING)) as ctx:
        open_ahead(ctx, held, 33, f"{key}:ahead")
    with cast.staff("end", roles.of(roles.END)) as ctx:
        _end(ctx, held, f"{key}:end")

    def stands() -> tuple:
        """The books, and how many papers the account has."""
        with cast.staff("finance", roles.FINANCE) as ctx:
            papers = ctx.db.scalars(
                select(BillingDocument.id).where(
                    BillingDocument.billing_account_id
                    == UUID(held.ids["account_of_customer"])
                )
            ).all()
            return len(papers), *(
                balance(ctx, held.ids[f"account:{name}"])
                for name in ("cash", "revenue", "customer_credit", "receivable")
            )

    with cast.staff("finance", roles.FINANCE) as ctx:
        ended = ctx.db.get(SubscriptionContract, UUID(held.ids["subscription"]))
        assert str(ended.status) == "cancelled", ended.status
    before = stands()
    assert before[-1] == 0, "a prepaid customer has a debt"
    for _ in range(2):
        run_charges(cast, later=timedelta(days=32))
        assert len(periods(cast, held)) == 1, "an ended service was charged again"
        assert stands() == before, "the run changed an amount after the end"
    with cast.staff("finance", roles.FINANCE) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 6, 7, 9, 12})
