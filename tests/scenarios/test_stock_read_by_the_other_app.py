"""The other application reads the stock kept here: items with their group, the
free quantity in each place, and the free serial numbers, with a key made for
the connection. After a piece is issued the next read says so. Cost, value and
accounts never travel. Written new, not run.

Stand-ins: the other application is a reader in this process; the secret keys
are hashed with is made up; the list's job is started by the walk.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_inventory import stock_share
from dotmac_inventory.models import Serial
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.other_app import connection_key, hashing_keys, reading
from tests.scenarios.people import Cast

_UNUSED = ("lot", "lot_code", "serial", "serial_numbers", "place", "reservation")
_NEVER = ("cost", "value", "price", "currency", "account", "supplier", "holder")
_BOSS = ("first administrator", "staff")
_STORE = ("storekeeper", "stores")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with hashing_keys():
        yield made
    made.close()


def _move(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    given: dict[str, str],
    line: dict[str, str],
) -> None:
    with cast.acting(*_STORE) as ctx:
        make(
            ctx,
            held,
            key,
            name,
            "stock_movement",
            given={"happened_on": ctx.now.date().isoformat(), **given},
            lines={
                "stock_movement_line": [
                    {
                        "item": held.ids["item"],
                        **dict.fromkeys(_UNUSED, ""),
                        **line,
                    }
                ]
            },
        )
        act(ctx, held, f"{key}:book", name, "stock_movement", "book")


def _shared(records: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [record for record in records if record["kind"] == kind]


@pytest.mark.journey("E36")
def test_the_other_application_reads_the_stock(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    numbers = (f"SN-{held.run[:6]}-A", f"SN-{held.run[:6]}-B")
    with cast.acting(*_BOSS) as ctx:
        open_books(ctx, held, f"{key}:books")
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
    with cast.acting(*_STORE) as ctx:
        make(
            ctx,
            held,
            f"{key}:group",
            "group",
            "item_category",
            given={"name": f"Routers {held.run[:6]}"},
        )
        make(
            ctx,
            held,
            f"{key}:item",
            "item",
            "item",
            given={"category_id": held.ids["group"], "track_serials": "true"},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
    _move(
        cast,
        held,
        f"{key}:receive",
        "receipt",
        {
            "movement": "receipt",
            "to_warehouse": held.ids["warehouse"],
            "from_warehouse": "",
        },
        {"quantity": "2", "unit_cost": "50.00", "serial_numbers": "\n".join(numbers)},
    )
    cast.run_job("inventory", "inventory.stock_share")
    read_key = connection_key(cast, held, f"{key}:key", stock_share.READ_SCOPE)

    with reading(cast, stock_share.RESOURCE, read_key) as other:
        assert other.ask("made-up-wrong-key").status_code == 401
        first = other.changes()
        (item,) = _shared(first, "item")
        assert item["category"] == f"Routers {held.run[:6]}"
        assert item["serial_tracked"] and item["active"]
        (level,) = _shared(first, "level")
        assert Decimal(level["quantity"]) == 2 and level["place_code"]
        serials = {row["serial_number"]: row for row in _shared(first, "serial")}
        assert set(serials) == set(numbers)
        assert all(row["free"] for row in serials.values())
        assert not [
            field for row in first for field in row for no in _NEVER if no in field
        ], "money or a holder travels"

        with cast.acting(*_STORE) as ctx:
            piece = ctx.db.scalars(
                select(Serial.id).where(
                    Serial.tenant_id == ctx.tenant_id,
                    Serial.serial_number == numbers[0],
                )
            ).one()
        _move(
            cast,
            held,
            f"{key}:issue",
            "issue",
            {
                "movement": "issue",
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": "",
            },
            {"quantity": "1", "unit_cost": "", "serial": str(UUID(str(piece)))},
        )
        cast.run_job("inventory", "inventory.stock_share")
        later = other.changes()
        (gone,) = _shared(later, "serial")
        assert gone["serial_number"] == numbers[0]
        assert not gone["free"] and gone["place_code"] is None
        (left,) = _shared(later, "level")
        assert Decimal(left["quantity"]) == 1
        assert not _shared(later, "item"), "an unchanged item was sent again"
