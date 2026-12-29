"""What the supplier's bill says becomes the asset: its cost is nobody's typing.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import ASSET_KEEPER, SETUP
from tests.scenarios.supplying import new_supplier

PRICE = Decimal("1200.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E39")
def test_a_billed_laptop_is_an_asset_at_the_bills_price(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
        owed = open_account(ctx, held, "owed", "owed")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Computers")
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Laptops",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={
                "supplier_bill_line": [
                    {
                        "description": "Made-up laptop",
                        "billed": "1",
                        "unit_price": str(PRICE),
                        "tax": "",
                        "asset_category_id": held.ids["category"],
                    }
                ]
            },
        )
    # booking makes the asset, which asks for its cost right
    booker = frozenset(roles.BOOK_BILL) | {"assets.asset.cost"}
    with cast.staff("bill booker", booker) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        asset = ctx.db.scalars(
            select(Asset).where(
                Asset.tenant_id == ctx.tenant_id,
                Asset.category_id == UUID(held.ids["category"]),
            )
        ).one()
        cost = ctx.db.scalars(
            select(AssetBook.cost).where(
                AssetBook.tenant_id == ctx.tenant_id, AssetBook.asset_id == asset.id
            )
        ).one()
        assert cost == PRICE, "the asset's cost is not the bill's price"
        # booked where the category says, not where anybody typed
        assert balance(ctx, accounts["asset_account_id"]) == PRICE
        assert balance(ctx, owed) == -PRICE
