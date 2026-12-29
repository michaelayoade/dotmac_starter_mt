"""Equipment goes out and comes back: two numbered pieces are moved to the
technician's van and used on a visit; one comes back good and is in the store
again, one comes back broken and is thrown away.

Collecting on cancellation and retiring the customer's device are
test_customer_leaves' and test_first_device_comes_back's. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_inventory.models import Item, ReturnCondition, Serial
from dotmac_inventory.settings import TAKE_BACK
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP, STOCK_SETUP, of
from tests.scenarios.test_stock_transfer import _held_at

_COST = Decimal("50.00")
_STORE = ("store", "stores")
_UNUSED = dict.fromkeys(("lot", "lot_code", "place", "reservation"), "")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _setup(cast: Cast, held: Held, key: str) -> None:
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
        given = {"track_serials": "true"}
        make(ctx, held, f"{key}:item", "item", "item", given=given)
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
        make(ctx, held, f"{key}:van", "van", "warehouse")
    # the company lets used pieces come back (off at the start)
    cast.switch_on(TAKE_BACK)
    # a company is given its usual return conditions by the job
    cast.run_job("inventory", "inventory.reserve_sold")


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
                    {"item": held.ids["item"], **_UNUSED, **line},
                ]
            },
        )
        act(ctx, held, f"{key}:book", name, "stock_movement", "book")


@pytest.mark.journey("J51")
def test_equipment_goes_out_and_comes_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    good, broken = f"G-{held.run[:8]}", f"X-{held.run[:8]}"
    _setup(cast, held, key)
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
        {
            "quantity": "2",
            "unit_cost": str(_COST),
            "serial": "",
            "serial_numbers": f"{good}\n{broken}",
        },
    )
    with cast.acting(*_STORE) as ctx:
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        pieces = {
            row.serial_number: str(row.id)
            for row in ctx.db.scalars(
                select(Serial).where(Serial.tenant_id == ctx.tenant_id)
            )
        }

    # issued to the technician: each piece is moved to their van
    for number in (good, broken):
        _move(
            cast,
            held,
            f"{key}:issue:{number}",
            f"issue:{number}",
            {
                "movement": "transfer",
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": held.ids["van"],
            },
            {
                "quantity": "1",
                "unit_cost": "",
                "serial": pieces[number],
                "serial_numbers": "",
            },
        )
    with cast.acting(*_STORE) as ctx:
        assert _held_at(ctx, held, "van") == 2, "not in the van"
        assert _held_at(ctx, held, "warehouse") == 0

    # recorded on the job and approved
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"warehouse_id": held.ids["van"]},
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
    with cast.acting("technician", "field_technician") as ctx:
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        used = {
            "item_code": sku,
            "quantity": "2",
            "serial_numbers": f"{good}\n{broken}",
        }
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    with cast.acting("planner", "planner") as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.acting(*_STORE) as ctx:
        assert _held_at(ctx, held, "van") == 0, "used and still in the van"
    with cast.acting("accountant", "accountant") as ctx:
        assert balance(ctx, held.ids["own:cost_account"]) == 2 * _COST

    # both come back, each with its condition
    with cast.acting(*_STORE) as ctx:
        found = {
            row.code: str(row.id)
            for row in ctx.db.scalars(
                select(ReturnCondition).where(
                    ReturnCondition.tenant_id == ctx.tenant_id
                )
            )
        }
    for number, condition in ((good, "good"), (broken, "broken")):
        with cast.acting(*_STORE) as ctx:
            held.ids[number] = pieces[number]
            answers = {"found": found[condition], "into": held.ids["warehouse"]}
            act(
                ctx,
                held,
                f"{key}:back:{number}",
                number,
                "serial_number",
                "take_back",
                values=answers,
            )

    def status(ctx, number: str) -> str:  # type: ignore[no-untyped-def]
        row = ctx.db.get(Serial, UUID(pieces[number]), populate_existing=True)
        return str(row.status)

    with cast.acting(*_STORE) as ctx:
        assert status(ctx, good) == "available"
        assert status(ctx, broken) == "broken"
        assert _held_at(ctx, held, "warehouse") == 1, "only the good one is stock"
    with cast.acting("accountant", "accountant") as ctx:
        # the good one's cost came back; the broken one stays a cost
        assert balance(ctx, held.ids["own:cost_account"]) == _COST

    with cast.acting(*_STORE) as ctx:
        act(ctx, held, f"{key}:thrown", broken, "serial_number", "thrown_away")
        assert status(ctx, broken) == "scrapped"
        assert _held_at(ctx, held, "warehouse") == 1, "throwing away moved stock"
    with cast.acting("accountant", "accountant") as ctx:
        assert balance(ctx, held.ids["own:cost_account"]) == _COST
