"""A payment that bounced is not a gift: the invoice is owed again and nothing
of the money stays the customer's. By hand, a postpaid invoice of 107.50:
recorded as paid (107.50 in, nothing owed); it bounces: nothing in, 107.50 owed,
the income unchanged, no credit and no goodwill. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BOUNCE, FINANCE


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_a_bounced_payment_is_owed_again(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.staff("finance", FINANCE) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:paid",
            values={
                "amount": TOTAL,
                "paid_on": datetime.now(UTC).date().isoformat(),
                "reference": f"PAY-{held.run[:10]}",
                "paid_into": "not known",
            },
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "not paid"
        payment = ctx.db.scalars(select(ConfirmedSettlement.id)).one()
    with cast.staff("finance", BOUNCE) as ctx:
        carry_out(
            ctx,
            ConfirmedSettlement,
            "bounced",
            payment,
            key=f"{key}:bounced",
            values={"back": "", "why": "The bank returned it"},
        )
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["account:receivable"])
        assert owed == Decimal(TOTAL), "not owed again"
        assert balance(ctx, held.ids["account:cash"]) == 0
        for account in ("customer_credit", "prepaid_funding", "non_cash_credit_cost"):
            left = balance(ctx, held.ids[f"account:{account}"])
            assert left == 0, f"a bounce gave something: {account} {left}"
        assert balance(ctx, held.ids["account:revenue"]) == Decimal("-100.00")
    with cast.staff("finance", BOUNCE) as ctx:
        before = balance(ctx, held.ids["account:receivable"])
    # nothing of it is left to take back
    with (
        pytest.raises(ActionRefused) as said,
        cast.staff("finance", BOUNCE) as ctx,
    ):
        carry_out(
            ctx,
            ConfirmedSettlement,
            "bounced",
            payment,
            key=f"{key}:bounced:twice",
            values={"back": "", "why": "Pressed twice"},
        )
    assert said.value.word.default == "That amount is not possible here"
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["account:receivable"])
        assert owed == before, "bounced twice"
