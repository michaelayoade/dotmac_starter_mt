"""On a filled database: a paid prepaid period is credited in full, then the
payment bounces. The period stays given. The period is charged, and the run made
again, with charging switched on. Written, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.money_commands import CreditInvoice, GiveMoneyBack
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_subscriptions.charges import line_state
from dotmac_subscriptions.models import SubscriptionLineCharge
from sqlalchemy import select

from tests.scenarios.charging_pressed import run_charges
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CREDIT, FINANCE, GIVE_BACK, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import billing, money


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _row(ctx: ListContext, held: Held) -> SubscriptionLineCharge:
    rows = ctx.db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.contract_id == UUID(held.ids["subscription"])
        )
    ).all()
    assert len(rows) == 1, "only the month paid"
    return rows[0]


def _books(cast: Cast, held: Held) -> tuple:
    with cast.staff("finance", FINANCE) as ctx:
        return tuple(
            balance(ctx, held.ids[f"account:{name}"])
            for name in ("cash", "revenue", "customer_credit", "receivable")
        )


@pytest.mark.journey("J40")
def test_a_bounce_after_a_credit_note_takes_the_money_not_the_period(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    with cast.staff("finance", of(CREDIT, GIVE_BACK)) as ctx:
        paid = line_state(ctx.db, ctx.tenant_id, _row(ctx, held))
        assert paid is not None and paid.state == "paid"
        # 100 for the month, credited whole: 100 unused
        billing(
            ctx,
            "billing.invoice.credit",
            CreditInvoice(
                invoice_id=paid.invoice_id,
                total=money(),
                occurred_at=ctx.now,
                source_ref=f"{key}:credit",
                reason="goodwill",
                actor_ref=str(ctx.actor_id),
            ),
            f"{key}:credit",
        )
        # the same 100 bounces: unused 0, nothing to take from the invoice
        billing(
            ctx,
            "billing.payment.bounce",
            GiveMoneyBack(
                settlement_id=UUID(held.ids["settlement"]),
                amount=money(),
                occurred_at=ctx.now,
                source_ref=f"{key}:bounce",
                reason="bounced",
                actor_ref=str(ctx.actor_id),
                never_came_in=True,
            ),
            f"{key}:bounce",
        )
    before = _books(cast, held)
    assert before[-1] == 0, "a prepaid customer has a debt"
    for _ in range(2):
        run_charges(cast)
        with cast.staff("finance", FINANCE) as ctx:
            row = _row(ctx, held)
            after = line_state(ctx.db, ctx.tenant_id, row)
            assert after is not None and after.state == "taken_back"
            assert after.ends_at == paid.ends_at
            assert row.credit_why == "goodwill" and not row.credit_left
        assert _books(cast, held) == before, "the run changed an amount"
    with cast.staff("finance", FINANCE) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 6, 7, 9, 12})
