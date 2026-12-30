"""A month credited in full, and the next one billed. By hand, a prepaid plan of
100.00: paid and charged; credited, so no income and 100.00 the customer's to
use; the next month takes it: 100.00 income, nothing left, nothing owed, and the
money that came in is still 100.00. Both months are charged by the run with
charging switched on. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CREDIT, FINANCE, SETUP, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_the_month_after_a_credited_one_is_billed(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key, by_run=True)
    with cast.staff("setup", SETUP) as ctx:
        # the walk charges again 32 days ahead
        open_ahead(ctx, held, 33, f"{key}:ahead")
    price = Decimal(PRICE)
    account = UUID(held.ids["account_of_customer"])
    of_account = select(BillingDocument.id).where(
        BillingDocument.billing_account_id == account
    )
    with cast.staff("finance", of(CREDIT)) as ctx:
        invoice = ctx.db.scalars(of_account).one()
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            invoice,
            key=f"{key}:credit",
            values={"line": "", "amount": PRICE, "ticket": "", "why": "Month down"},
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == 0
        assert balance(ctx, held.ids["account:customer_credit"]) == -price

    for _ in range(2):
        run_charges(cast, later=timedelta(days=32))
        _, second = periods(cast, held)
        assert second.invoice_id, f"their own credit did not pay it: {second}"
        with cast.staff("finance", FINANCE) as ctx:
            papers = ctx.db.scalars(of_account).all()
            assert len(papers) == 3, "invoice, credit note and the next invoice"
            assert balance(ctx, held.ids["account:revenue"]) == -price
            assert balance(ctx, held.ids["account:customer_credit"]) == 0
            assert balance(ctx, held.ids["account:receivable"]) == 0
            assert balance(ctx, held.ids["account:cash"]) == price
