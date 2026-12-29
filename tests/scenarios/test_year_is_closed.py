"""A year is closed: 100.00 of sales and 30.00 of cost are emptied into retained
earnings, and taking the closing back puts them where they were. Made-up data.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_accounting.ledger_settings import RETAINED_EARNINGS
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP

YEAR_END = frozenset(
    {
        "accounting.account.read",
        "accounting.fiscal_year.read",
        "accounting.year_close.read",
        "accounting.year.close",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E4")
def test_a_year_is_closed_and_the_closing_taken_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    day = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        sales = open_account(ctx, held, "sales", "income")
        cost = open_account(ctx, held, "cost", "cost")
        bank = open_account(ctx, held, "bank", "asset")
        retained = open_account(ctx, held, "retained", "owed")
        upsert_by_key(
            ctx.db,
            RETAINED_EARNINGS.domain,
            RETAINED_EARNINGS.key,
            retained,
            tenant_id=ctx.tenant_id,
        )
    pairs = ((bank, sales, "100.00"), (cost, bank, "30.00"))
    booked(cast, held, f"{key}:year", "trading", day, pairs)
    with cast.staff("accounts", YEAR_END) as ctx:
        given = {"fiscal_year_id": held.ids[f"books:year:{day.year}"]}
        make(ctx, held, f"{key}:closing", "closing", "year_close", given=given)
    with cast.staff("accounts", YEAR_END) as ctx:
        act(ctx, held, f"{key}:book", "closing", "year_close", "book")
    with cast.staff("accounts", YEAR_END) as ctx:
        assert balance(ctx, sales) == Decimal(0)
        assert balance(ctx, cost) == Decimal(0)
        assert balance(ctx, retained) == Decimal("-70.00")
    with cast.staff("accounts", YEAR_END) as ctx:
        act(
            ctx,
            held,
            f"{key}:back",
            "closing",
            "year_close",
            "reverse",
            values={"why": "walk"},
        )
    with cast.staff("accounts", YEAR_END) as ctx:
        assert balance(ctx, sales) == Decimal("-100.00")
        assert balance(ctx, cost) == Decimal("30.00")
        assert balance(ctx, retained) == Decimal(0)
