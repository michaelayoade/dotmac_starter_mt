"""A stock count: two on the books, one on the shelf. One person with the rights
counts and books, and the shortage stands in the adjustment account. A second
person is never compulsory. Switched on, the one who counted is refused and
another approves. A prepared count sheet left untouched changes nothing. A lot
and serial numbers are counted on lines the counter enters. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_inventory import settings as stock_settings
from dotmac_inventory.models import Lot, LotBalance, StockBalance, StockDocument
from dotmac_inventory.service import InventoryError, TraceabilityRequired
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import HEAD, open_books_hired
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_equipment_is_installed import (
    ADMINISTRATOR,
    STORES,
    _receive,
    stock_setup_hired,
)

_UNTRACKED = ("lot", "lot_code", "serial", "serial_numbers", "place", "reservation")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E34", "E37")
def test_a_count_finds_one_missing(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    open_books_hired(cast, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting(*STORES) as ctx:
        _receive(ctx, held, f"{key}:receive")

    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:count",
            "count",
            "stock_movement",
            given={
                "movement": "count",
                "happened_on": datetime.now(UTC).date().isoformat(),
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": "",
            },
            lines={
                "stock_movement_line": [
                    {"item": held.ids["item"], "quantity": "1", "unit_cost": ""}
                ]
            },
        )
    with cast.acting(*STORES) as ctx:
        carry_out(
            ctx,
            kind("stock_movement").model,
            "book",
            UUID(held.ids["count"]),
            key=f"{key}:book",
        )

    with cast.acting(*STORES) as ctx:
        on_hand = ctx.db.scalars(
            select(StockBalance.quantity_on_hand).where(
                StockBalance.tenant_id == ctx.tenant_id,
                StockBalance.item_id == UUID(held.ids["item"]),
            )
        ).one()
        assert on_hand == 1, "the count did not set what is there"
        assert balance(ctx, held.ids["own:stock_account"]) == 50
        assert balance(ctx, held.ids["own:adjustment_account"]) == 50

    _second_person(cast, held, f"{key}:second")
    _sheet(cast, held, f"{key}:sheet")
    _lot_and_serials(cast, held, f"{key}:tracked")


def _count(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    warehouse: str,
    lines: list[dict[str, str]],
    who: tuple[str, str] = STORES,
) -> UUID:
    with cast.acting(*who) as ctx:
        make(
            ctx,
            held,
            key,
            name,
            "stock_movement",
            given={
                "movement": "count",
                "happened_on": datetime.now(UTC).date().isoformat(),
                "from_warehouse": held.ids[warehouse],
                "to_warehouse": "",
            },
            lines={"stock_movement_line": lines},
        )
    return UUID(held.ids[name])


def _step(
    cast: Cast, who: tuple[str, str], record: UUID, action: str, key: str
) -> None:
    with cast.acting(*who) as ctx:
        carry_out(ctx, kind("stock_movement").model, action, record, key=key)


def _on_hand(cast: Cast, item: str, warehouse: str) -> Decimal:
    with cast.acting(*STORES) as ctx:
        return ctx.db.scalars(
            select(StockBalance.quantity_on_hand).where(
                StockBalance.tenant_id == ctx.tenant_id,
                StockBalance.item_id == UUID(item),
                StockBalance.warehouse_id == UUID(warehouse),
            )
        ).one()


def _second_person_needed(cast: Cast, needed: bool) -> None:
    spec = stock_settings.COUNT_SECOND_PERSON
    with cast.acting(*ADMINISTRATOR) as ctx:
        upsert_by_key(
            ctx.db,
            spec.domain,
            spec.key,
            "true" if needed else "false",
            tenant_id=ctx.tenant_id,
        )


def _second_person(cast: Cast, held: Held, key: str) -> None:
    """Switched on: the one that was left is counted as gone."""
    _second_person_needed(cast, True)
    line = {"item": held.ids["item"], "quantity": "0", "unit_cost": ""}
    count = _count(cast, held, f"{key}:count", "checked", "warehouse", [line])
    # nobody has approved it
    with pytest.raises(InventoryError, match="approve it first"):
        _step(cast, STORES, count, "book", f"{key}:early")
    _step(cast, HEAD, count, "approve", f"{key}:yes")
    _step(cast, STORES, count, "book", f"{key}:book")
    assert _on_hand(cast, held.ids["item"], held.ids["warehouse"]) == 0
    # who counted is no second person, whatever they may approve
    theirs = _count(
        cast, held, f"{key}:theirs", "theirs", "warehouse", [line], ADMINISTRATOR
    )
    with pytest.raises(InventoryError, match="Somebody other than who counted"):
        _step(cast, ADMINISTRATOR, theirs, "approve", f"{key}:own")
    _second_person_needed(cast, False)


def _take_in(
    ctx: ListContext,
    held: Held,
    key: str,
    name: str,
    warehouse: str,
    item: str,
    **said: str,
) -> None:
    line = {
        "item": item,
        "quantity": "2",
        "unit_cost": "50.00",
        **dict.fromkeys(_UNTRACKED, ""),
        **said,
    }
    make(
        ctx,
        held,
        key,
        name,
        "stock_movement",
        given={
            "movement": "receipt",
            "happened_on": ctx.now.date().isoformat(),
            "to_warehouse": held.ids[warehouse],
            "from_warehouse": "",
        },
        lines={"stock_movement_line": [line]},
    )
    act(ctx, held, f"{key}:book", name, "stock_movement", "book")


def _sheet(cast: Cast, held: Held, key: str) -> None:
    """A sheet for everything in a second warehouse, booked untouched."""
    with cast.acting(*STORES) as ctx:
        make(ctx, held, f"{key}:warehouse", "shelf", "warehouse")
    with cast.acting(*STORES) as ctx:
        _take_in(ctx, held, f"{key}:in", "stocked", "shelf", held.ids["item"])
    with cast.acting(*STORES) as ctx:
        act(ctx, held, f"{key}:one", "shelf", "warehouse", "count_sheet")
    # one is open already
    # today this ends in ActionFailed: the action lets ConflictError out
    with (
        cast.acting(*STORES) as ctx,
        pytest.raises(ActionRefused) as said,
    ):
        act(ctx, held, f"{key}:two", "shelf", "warehouse", "count_sheet")
    assert said.value.word is not None
    assert said.value.word.default == "A count of this warehouse is already open."
    with cast.acting(*STORES) as ctx:
        sheet = ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.from_warehouse == UUID(held.ids["shelf"]),
                StockDocument.movement == "count",
            )
        ).one()
    _step(cast, STORES, sheet, "book", f"{key}:book")
    assert _on_hand(cast, held.ids["item"], held.ids["shelf"]) == 2


def _lot_and_serials(cast: Cast, held: Held, key: str) -> None:
    """One of a lot of two is left, and one of two numbered pieces."""
    numbers = (f"WALK-{held.run[:6]}-A", f"WALK-{held.run[:6]}-B")
    with cast.acting(*STORES) as ctx:
        for name, tracked in (
            ("lotted", "track_lots"),
            ("numbered", "track_serials"),
        ):
            make(ctx, held, f"{key}:{name}", name, "item", given={tracked: "true"})
        make(ctx, held, f"{key}:warehouse", "cage", "warehouse")
    with cast.acting(*STORES) as ctx:
        _take_in(
            ctx,
            held,
            f"{key}:in-lot",
            "lot_in",
            "cage",
            held.ids["lotted"],
            lot_code="WALK-LOT",
        )
        _take_in(
            ctx,
            held,
            f"{key}:in-numbers",
            "numbers_in",
            "cage",
            held.ids["numbered"],
            serial_numbers="\n".join(numbers),
        )
    with cast.acting(*STORES) as ctx:
        lot = ctx.db.scalars(
            select(Lot.id).where(
                Lot.tenant_id == ctx.tenant_id,
                Lot.item_id == UUID(held.ids["lotted"]),
            )
        ).one()
    one_lot = {"item": held.ids["lotted"], "quantity": "1", "unit_cost": ""}
    # a lot item's count names its lot
    with pytest.raises(TraceabilityRequired, match="name the lot"):
        unnamed = _count(cast, held, f"{key}:no-lot", "unnamed", "cage", [one_lot])
        _step(cast, STORES, unnamed, "book", f"{key}:no-lot-b")
    one_piece = {
        "item": held.ids["numbered"],
        "quantity": "1",
        "unit_cost": "",
        "serial_numbers": numbers[0],
    }
    count = _count(
        cast,
        held,
        f"{key}:count",
        "cage_count",
        "cage",
        [{**one_lot, "lot": str(lot)}, one_piece],
    )
    _step(cast, STORES, count, "book", f"{key}:book")
    with cast.acting(*STORES) as ctx:
        left = ctx.db.scalars(
            select(LotBalance.quantity_on_hand).where(
                LotBalance.tenant_id == ctx.tenant_id, LotBalance.lot_id == lot
            )
        ).one()
        assert left == 1, "the lot was not counted down"
    assert _on_hand(cast, held.ids["numbered"], held.ids["cage"]) == 1
