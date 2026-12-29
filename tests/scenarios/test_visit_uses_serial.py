"""Two serial-numbered pieces come into a store and a visit uses one of them: the
store is left with the other. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inventory.models import Item, Serial, StockDocument
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import NO_RIGHT, Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    APPROVE_VISIT,
    DO_VISIT,
    RECEIVE_STOCK,
    SETUP,
    STOCK_SETUP,
    of,
)
from tests.scenarios.test_stock_transfer import _held_at


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J56")
def test_a_visit_uses_one_numbered_piece(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    used, kept = f"A-{held.run[:8]}", f"B-{held.run[:8]}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        accounts = {
            name: open_account(ctx, held, name, group)
            for name, group in (
                ("stock_account", "asset"),
                ("cost_account", "cost"),
                ("intake_account", "owed"),
                ("adjustment_account", "cost"),
                ("difference_account", "cost"),
            )
        }
        make(
            ctx,
            held,
            f"{key}:posting",
            "posting",
            "stock_posting",
            given={"name": "Stock", "books": "true", **accounts},
        )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"track_serials": "true"},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
    unused = dict.fromkeys(("lot", "lot_code", "serial", "place", "reservation"), "")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        line = {
            "item": held.ids["item"],
            "quantity": "2",
            "unit_cost": "50.00",
            "serial_numbers": f"{used}\n{kept}",
            **unused,
        }
        make(
            ctx,
            held,
            f"{key}:receive",
            "receipt",
            "stock_movement",
            given={
                "movement": "receipt",
                "happened_on": ctx.now.date().isoformat(),
                "to_warehouse": held.ids["warehouse"],
                "from_warehouse": "",
            },
            lines={"stock_movement_line": [line]},
        )
        act(ctx, held, f"{key}:book", "receipt", "stock_movement", "book")
    with cast.staff("field", of(DO_VISIT)) as ctx:
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"warehouse_id": held.ids["warehouse"]},
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        # the visit's own page records what is used: a new visit has no lines
        piece = {"item_code": sku, "quantity": "1", "serial_numbers": used}
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=piece)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        assert _held_at(ctx, held, "warehouse") == 1
        stores = {
            row.serial_number: row.warehouse_id
            for row in ctx.db.scalars(
                select(Serial).where(Serial.tenant_id == ctx.tenant_id)
            )
        }
        assert stores[kept] == UUID(held.ids["warehouse"])
        assert stores[used] != stores[kept], "the used piece is still in the store"
    # the approval right is all it takes; Stock itself still refuses a reversal
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        movement = ctx.db.scalar(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.caused_by == held.ids["visit"],
            )
        )
        held.ids["stock_movement"] = str(movement)
        with pytest.raises(NO_RIGHT):
            act(
                ctx,
                held,
                f"{key}:reverse-in-stock",
                "stock_movement",
                "stock_movement",
                "reverse",
                values={"why": "Not through the visit."},
            )
        act(
            ctx,
            held,
            f"{key}:take-back",
            "visit",
            "visit",
            "take_back_approval",
            values={"why": "Wrong piece recorded."},
        )
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        assert _held_at(ctx, held, "warehouse") == 2, "the piece did not come back"
    # approved again, the movement gets a number of its own
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        act(ctx, held, f"{key}:approve-again", "visit", "visit", "approve")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        assert _held_at(ctx, held, "warehouse") == 1
