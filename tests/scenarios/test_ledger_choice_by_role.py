"""The head of finance chooses a group's ledger accounts, moves a group under
another and moves an item, each shown first and confirmed with its seal
(D-1475). The books and their accounts are set up beside the pages: an account
has no create action. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_inventory.models import Item, ItemCategory
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP, STOCK_SETUP, of

HEAD = ("finance head", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E33", part=True)
def test_the_head_of_finance_chooses_where_stock_is_booked(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        company = {
            name: open_account(ctx, held, name, group)
            for name, group in (
                ("stock_account", "asset"),
                ("cost_account", "cost"),
                ("intake_account", "owed"),
                ("adjustment_account", "cost"),
                ("difference_account", "cost"),
            )
        }
        own = open_account(ctx, held, "group_stock", "asset")
        make(
            ctx,
            held,
            f"{key}:posting",
            "posting",
            "stock_posting",
            given={"name": "Stock", "books": "true", **company},
        )

    with cast.acting(*HEAD) as ctx:
        for name in ("above", "group"):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "item_category",
                given={"code": f"{name[0].upper()}{held.run}"},
            )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"sku": f"item-{held.run}", "category_id": held.ids["above"]},
        )
    # 1. the group's own stock account
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:accounts",
            "group",
            "item_category",
            "accounts",
            values={"stock": own, "cost": "", "adjustment": ""},
        )
    # 2. the group under another
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:under",
            "group",
            "item_category",
            "move",
            values={"under": held.ids["above"]},
        )
    # 3. the item into that group, with no account of its own
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:moved",
            "item",
            "item",
            "move",
            values={"group": held.ids["group"], "stock": ""},
        )
    with cast.acting(*HEAD) as ctx:
        group = ctx.db.get(ItemCategory, UUID(held.ids["group"]))
        item = ctx.db.get(Item, UUID(held.ids["item"]))
        assert str(group.stock_account) == own, "the chosen account is not kept"
        assert str(group.parent) == held.ids["above"], "the group did not move"
        assert str(item.category_id) == held.ids["group"], "the item did not move"
