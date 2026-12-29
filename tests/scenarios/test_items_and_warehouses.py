"""Items and warehouses are kept: groups of items in groups, an item in a group,
a warehouse, and items taken in from a file's rows.
The journey ends here: ERP has pages for price lists and bills of materials
that nothing reads, so neither is built. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.doctype_resource import import_rows
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E33")
def test_items_and_warehouses_are_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    item = kind("item")
    rights = frozenset(
        right
        for right in (
            "inventory.item.read",
            "inventory.item.change",
            "inventory.item_category.read",
            "inventory.item_category.change",
            "inventory.warehouse.read",
            "inventory.warehouse.change",
            item.model.__kind__.import_right,
        )
        if right
    )
    with cast.staff("store keeper", rights) as ctx:
        make(ctx, held, f"{key}:group", "group", "item_category")
        make(
            ctx,
            held,
            f"{key}:subgroup",
            "subgroup",
            "item_category",
            given={"parent": held.ids["group"]},
        )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"category_id": held.ids["subgroup"]},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
    heading = {name: said for said, name in item.headings.items()}
    rows = [
        {
            heading["sku"]: f"{number}-{held.run[:8]}",
            heading["name"]: f"Made-up {number}",
            heading["base_uom"]: "each",
        }
        for number in ("one", "two")
    ]
    with cast.staff("store keeper", rights) as ctx:
        made, refused = import_rows(ctx, item, rows, key=f"{key}:items")
        assert len(made) == 2 and not refused, refused
