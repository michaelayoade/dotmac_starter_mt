"""Assets case (finding F3): an asset is written down from its own screen. The
book value moves once, by one journal.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_asset import COST, STORES


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E41")
def test_an_impairment_books_one_journal(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    bought = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
    with cast.acting(*HEAD) as ctx:
        given = {
            "code": f"C{held.run[:6]}",
            "name": "Laptops",
            "months": "12",
            "residual_percent": "0",
            **accounts,
        }
        make(ctx, held, f"{key}:category", "category", "asset_category", given=given)
    with cast.acting(*STORES) as ctx:
        given = {"name": "Laptop", "acquired_on": bought.isoformat()}
        make(ctx, held, f"{key}:asset", "asset", "asset", given=given)
    cost = {"category": held.ids["category"], "cost": str(COST), "currency": "NGN"}
    for who, step, values in (
        (ACCOUNTANT, "record_cost", cost),
        (STORES, "put_in_use", {"on": bought.isoformat()}),
    ):
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                kind("asset").model,
                step,
                UUID(held.ids["asset"]),
                key=f"{key}:{step}",
                values=values,
            )
    half = (Decimal(COST) / 2).quantize(Decimal("0.01"))
    with cast.acting(*ACCOUNTANT) as ctx:
        before = ctx.db.scalar(select(func.count()).select_from(JournalEntry))
        make(
            ctx,
            held,
            f"{key}:down",
            "down",
            "asset_valuation",
            given={
                "asset_id": held.ids["asset"],
                "way": "impairment",
                "day": today.isoformat(),
                "assessed": str(half),
                "basis": "Damaged",
            },
        )
        act(ctx, held, f"{key}:book", "down", "asset_valuation", "book")
    with cast.acting(*ACCOUNTANT) as ctx:
        after = ctx.db.scalar(select(func.count()).select_from(JournalEntry))
        assert after == before + 1, "not exactly one journal"
        written = balance(ctx, accounts["written_off_account_id"])
        assert written == half - Decimal(COST), written
