"""Stock moved from one place to another: received in one warehouse, transferred,
and counted where it now is; the books' total does not change. A second one goes
in two steps, sent and then received, with a numbered piece.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_inventory.models import Serial, StockBalance, StockDocument
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books_hired
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_equipment_is_installed import (
    _NOT_TRACKED,
    STORES,
    _receive,
    stock_setup_hired,
)
from tests.scenarios.test_stock_count import _take_in


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _held_at(ctx, held: Held, place: str) -> Decimal:  # type: ignore[no-untyped-def]
    found = ctx.db.scalar(
        select(StockBalance.quantity_on_hand).where(
            StockBalance.tenant_id == ctx.tenant_id,
            StockBalance.item_id == UUID(held.ids["item"]),
            StockBalance.warehouse_id == UUID(held.ids[place]),
        )
    )
    return Decimal(0) if found is None else found


@pytest.mark.journey("E34")
def test_stock_is_transferred(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    open_books_hired(cast, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting(*STORES) as ctx:
        make(ctx, held, f"{key}:other", "other", "warehouse")
    with cast.acting(*STORES) as ctx:
        _receive(ctx, held, f"{key}:receive")
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:transfer",
            "transfer",
            "stock_movement",
            given={
                "movement": "transfer",
                "happened_on": ctx.now.date().isoformat(),
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": held.ids["other"],
            },
            lines={
                "stock_movement_line": [
                    {
                        "item": held.ids["item"],
                        "quantity": "1",
                        "unit_cost": "",
                        **dict.fromkeys(_NOT_TRACKED, ""),
                    }
                ]
            },
        )
        act(ctx, held, f"{key}:move", "transfer", "stock_movement", "book")
    with cast.acting(*STORES) as ctx:
        assert _held_at(ctx, held, "warehouse") == 1
        assert _held_at(ctx, held, "other") == 1, "it did not arrive"
        assert balance(ctx, held.ids["own:stock_account"]) == Decimal(
            "100.00"
        ), "moving stock changed what it is worth"
    _sent_and_received(cast, held, f"{key}:two-steps")


def _sent_and_received(cast: Cast, held: Held, key: str) -> None:
    """A second transfer in two steps, with one numbered piece, by the person
    who keeps the stores."""
    numbers = (f"MOVE-{held.run[:6]}-A", f"MOVE-{held.run[:6]}-B")
    with cast.acting(*STORES) as ctx:
        make(ctx, held, f"{key}:way", "way", "warehouse")
        act(ctx, held, f"{key}:use", "way", "warehouse", "use_for_transit")
        make(
            ctx,
            held,
            f"{key}:numbered",
            "numbered",
            "item",
            given={"track_serials": "true"},
        )
        _take_in(
            ctx,
            held,
            f"{key}:in",
            "numbers_in",
            "warehouse",
            held.ids["numbered"],
            serial_numbers="\n".join(numbers),
        )
        stock_value = balance(ctx, held.ids["own:stock_account"])
    with cast.acting(*STORES) as ctx:
        untracked = dict.fromkeys(_NOT_TRACKED, "")
        # the piece is chosen from its list: a typed number is lost on the way (D-512)
        piece = ctx.db.scalars(
            select(Serial.id).where(
                Serial.tenant_id == ctx.tenant_id,
                Serial.serial_number == numbers[0],
            )
        ).one()
        make(
            ctx,
            held,
            f"{key}:transfer",
            "sent",
            "stock_movement",
            given={
                "movement": "transfer",
                "happened_on": ctx.now.date().isoformat(),
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": held.ids["other"],
            },
            lines={
                "stock_movement_line": [
                    {
                        "item": held.ids["item"],
                        "quantity": "1",
                        "unit_cost": "",
                        **untracked,
                    },
                    {
                        "item": held.ids["numbered"],
                        "quantity": "1",
                        "unit_cost": "",
                        **untracked,
                        "serial": str(piece),
                    },
                ]
            },
        )
        act(ctx, held, f"{key}:send", "sent", "stock_movement", "send")
    with cast.acting(*STORES) as ctx:
        assert _held_at(ctx, held, "warehouse") == 0
        assert _held_at(ctx, held, "way") == 1, "not on the way"
        assert _held_at(ctx, held, "other") == 1, "arrived before it was received"
    with cast.acting("second storekeeper", "stores") as ctx:
        arrival = ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.caused_by_kind == "transit",
                StockDocument.status == "draft",
            )
        ).one()
        carry_out(ctx, StockDocument, "book", arrival, key=f"{key}:received")
    with cast.acting("second storekeeper", "stores") as ctx:
        assert _held_at(ctx, held, "way") == 0
        assert _held_at(ctx, held, "other") == 2, "it did not arrive"
        where = dict(
            ctx.db.execute(
                select(Serial.serial_number, Serial.warehouse_id).where(
                    Serial.tenant_id == ctx.tenant_id,
                    Serial.item_id == UUID(held.ids["numbered"]),
                )
            ).all()
        )
        assert str(where[numbers[0]]) == held.ids["other"], "the number stayed"
        assert str(where[numbers[1]]) == held.ids["warehouse"]
        assert balance(ctx, held.ids["own:stock_account"]) == stock_value
