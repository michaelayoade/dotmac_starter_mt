"""What the ERP holds in stock is read here: the storekeeper marks an item for
field work and the field technician reads items, stock and serials. A later
reading changes the item's name and leaves the mark.

Stood in: the ERP, which serves its list on this computer; it is read over a
connection by the run the task runner polls with. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from dotmac_inventory.models import OtherStock
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, act
from tests.scenarios.other_app import keeping, sealing
from tests.scenarios.people import Cast, seen

STORES = ("storekeeper", "stores")
TECHNICIAN = ("field technician", "field_technician")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(made):
        yield made
    made.close()


def _sent(kind: str, **said: Any) -> dict[str, Any]:
    empty = dict.fromkeys(
        (
            "sku",
            "name",
            "unit",
            "category",
            "place_code",
            "place_name",
            "serial_number",
            "quantity",
            "as_at",
        )
    )
    flags = {"stocked": True, "serial_tracked": True, "free": True, "active": True}
    return {**empty, **flags, "kind": kind, **said}


@pytest.mark.journey("J56")
def test_the_erps_stock_is_used_in_the_field(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    sku, serial = f"ERP-{held.run[:6]}", f"ERPSN-{held.run[:8]}"
    rows = {
        "item": _sent("item", sku=sku, name="Made-up router"),
        "level": _sent("level", sku=sku, place_code="MAIN", quantity="3"),
        "serial": _sent("serial", sku=sku, serial_number=serial),
    }

    with keeping(cast, held, "stock", "other_stock") as (theirs, read):
        theirs.publish(*((name, 1, row) for name, row in rows.items()))
        read()
        with cast.acting(*STORES) as ctx:
            for row in ctx.db.scalars(
                select(OtherStock).where(OtherStock.tenant_id == ctx.tenant_id)
            ):
                held.ids[row.other_id] = str(row.id)
        assert set(rows) <= set(held.ids), "not every row of their list arrived"

        with cast.acting(*STORES) as ctx:
            act(ctx, held, f"{key}:mark", "item", "other_stock", "for_field_work")
        with (
            pytest.raises(ActionRefused, match=r"inventory\.item_row_only"),
            cast.acting(*STORES) as ctx,
        ):
            act(ctx, held, f"{key}:level", "level", "other_stock", "for_field_work")

        def reads(name: str) -> dict[str, Any]:
            with cast.acting(*TECHNICIAN) as ctx:
                found = seen(ctx, "other_stock", held.ids[name])
            assert found is not None, f"the technician does not see the {name}"
            return found

        assert reads("item")["name"] == "Made-up router" and reads("item")["usable"]
        assert Decimal(str(reads("level")["quantity"])) == 3
        assert reads("serial")["serial_number"] == serial
        assert not reads("serial")["usable"]
        with pytest.raises(ActionForbidden), cast.acting(*TECHNICIAN) as ctx:
            act(ctx, held, f"{key}:theirs", "item", "other_stock", "not_for_field_work")

        renamed = {**rows["item"], "name": "Made-up router, renamed"}
        theirs.publish(("item", 2, renamed))
        read()
    after = reads("item")
    assert after["name"] == "Made-up router, renamed"
    assert after["usable"], "the mark went with the new reading"
