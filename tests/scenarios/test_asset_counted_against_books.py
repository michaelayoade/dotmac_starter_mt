"""Two assets are counted against the books: one is found, one is not. The
missing one is scrapped by two more people, the count is marked corrected, and
the asset account in the ledger is left with the one that is there.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_assets.count_books import AGAINST_BOOKS
from dotmac_assets.models import AssetCount, AssetCountLine
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from sqlalchemy import select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_asset import COST, SECOND_HEAD, STORES


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E43")
def test_a_count_is_tied_to_the_ledger(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    bought = (today.replace(day=1) - timedelta(days=1)).replace(day=1)

    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        bank = open_account(ctx, held, "bank", "asset")
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
    asset_account = accounts["asset_account_id"]

    def press(who, record: str, code: str, action: str, **values: str) -> None:  # type: ignore[no-untyped-def]
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
                values=values,
            )

    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Printers",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
    for name in ("here", "gone"):
        with cast.acting(*STORES) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "asset",
                given={"name": name, "acquired_on": bought.isoformat()},
            )
        press(
            ACCOUNTANT,
            name,
            "asset",
            "record_cost",
            category=held.ids["category"],
            cost=str(COST),
            currency="NGN",
        )
        press(STORES, name, "asset", "put_in_use", on=bought.isoformat())
    # what they cost, as it was paid
    booked(
        cast,
        held,
        f"{key}:bought",
        "bought",
        bought,
        ((asset_account, bank, str(COST * 2)),),
    )

    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:count",
            "count",
            "asset_count",
            given={"title": "Year end", "planned_on": today.isoformat()},
        )
    press(STORES, "count", "asset_count", "start")
    with cast.acting(*STORES) as ctx:
        for name in ("here", "gone"):
            held.ids[f"line_{name}"] = str(
                ctx.db.scalars(
                    select(AssetCountLine.id).where(
                        AssetCountLine.count_id == UUID(held.ids["count"]),
                        AssetCountLine.asset_id == UUID(held.ids[name]),
                    )
                ).one()
            )
    for name, found in (("here", "found"), ("gone", "missing")):
        press(
            STORES,
            f"line_{name}",
            "asset_count_line",
            "mark",
            result=found,
            note="",
        )
    press(STORES, "count", "asset_count", "finish")
    with cast.acting(*STORES) as ctx:
        said = " / ".join(
            entry.text
            for entry in AGAINST_BOOKS.loader(
                ctx, held.ids["count"], limit=10, offset=0
            )
        )
        assert "1 not found" in said and "1 found" in said, said

    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:disposal",
            "disposal",
            "asset_disposal",
            given={
                "asset_id": held.ids["gone"],
                "method": "scrap",
                "requested_on": today.isoformat(),
                "disposal_reason": "Not found at the count",
                "proceeds": "0",
                "into": "",
            },
        )
    press(SECOND_HEAD, "disposal", "asset_disposal", "approve")
    press(HEAD, "disposal", "asset_disposal", "book")
    press(STORES, "count", "asset_count", "corrected")

    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, asset_account) == COST, "the ledger still holds both"
        assert balance(ctx, accounts["gain_loss_account_id"]) == Decimal(COST)
        # the register against the ledger, by the money check (9)
        assert_money_whole(ctx.db, ctx.tenant_id, expected={9})
    with cast.acting(*STORES) as ctx:
        row = ctx.db.get(AssetCount, UUID(held.ids["count"]))
        assert str(row.status) == "corrected", row.status
