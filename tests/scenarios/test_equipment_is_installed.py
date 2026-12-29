"""Equipment is installed: stock and work orders.

The kit is received into a warehouse, a visit is planned, done and approved,
and its material leaves stock. The sale of the device and its one bill are
test_equipment_sold_and_fitted's.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inventory.models import Item
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios import roles
from tests.scenarios.books import ACCOUNTANT, BOOKS, HEAD, open_account
from tests.scenarios.journey import Held, Step, act, make, play
from tests.scenarios.people import Cast

_STOCK = ("item", "warehouse", "stock_movement", "stock_posting", "account")
_VISIT = ("visit", "item", "warehouse", "stock_movement")

#: The kit is counted by quantity only.
_NOT_TRACKED = ("lot", "lot_code", "serial", "serial_numbers", "place", "reservation")


#: Who sets stock up where a walk hires them. No role of the pack sets the
#: accounts stock posts to: the first administrator does.
STORES = ("storekeeper", "stores")
ADMINISTRATOR = ("first administrator", "admin")


def _stock_setup(ctx: ListContext, held: Held, key: str) -> None:
    _stock_posting(ctx, held, key, _stock_accounts(ctx, held))
    _stock_goods(ctx, held, key)


def stock_setup_hired(cast: Cast, held: Held, key: str) -> None:
    """The same pages, each pressed by somebody hired with a role that has it."""
    with cast.acting(*ACCOUNTANT) as ctx:
        accounts = _stock_accounts(ctx, held)
    with cast.acting(*HEAD) as ctx:
        _stock_posting(ctx, held, key, accounts)
    with cast.acting(*STORES) as ctx:
        _stock_goods(ctx, held, key)


def _stock_accounts(ctx: ListContext, held: Held) -> dict[str, str]:
    return {
        name: open_account(ctx, held, name, group)
        for name, group in (
            ("stock_account", "asset"),
            ("cost_account", "cost"),
            ("intake_account", "owed"),
            ("adjustment_account", "cost"),
            ("difference_account", "cost"),
        )
    }


def _stock_posting(
    ctx: ListContext, held: Held, key: str, accounts: dict[str, str]
) -> None:
    make(
        ctx,
        held,
        f"{key}:posting",
        "posting",
        "stock_posting",
        given={"name": "Stock", "books": "true", **accounts},
    )


def _stock_goods(ctx: ListContext, held: Held, key: str) -> None:
    # counted in "each", as the walks' order and receipt lines say it
    make(ctx, held, f"{key}:item", "item", "item", given={"base_uom": "each"})
    make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")


def _receive(ctx: ListContext, held: Held, key: str) -> None:
    line = {
        "item": held.ids["item"],
        "quantity": "2",
        "unit_cost": "50.00",
        **dict.fromkeys(_NOT_TRACKED, ""),
    }
    given = {
        "movement": "receipt",
        "happened_on": ctx.now.date().isoformat(),
        "to_warehouse": held.ids["warehouse"],
        "from_warehouse": "",
    }
    make(
        ctx,
        held,
        key,
        "receipt",
        "stock_movement",
        given=given,
        lines={"stock_movement_line": [line]},
    )
    act(ctx, held, f"{key}:book", "receipt", "stock_movement", "book")


def _visit(ctx: ListContext, held: Held, key: str) -> None:
    sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
    make(
        ctx,
        held,
        key,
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
    used = {"item_code": sku, "quantity": "1"}
    act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
    act(ctx, held, f"{key}:done", "visit", "visit", "complete")


def _approve(ctx: ListContext, held: Held, key: str) -> None:
    act(ctx, held, key, "visit", "visit", "approve")


@pytest.mark.journey("J55", "J56")
@pytest.mark.journey("J2", "J49", "J51")
def test_equipment_is_installed(world: World) -> None:
    play(
        world,
        [
            BOOKS,
            Step(
                "stock setup",
                _STOCK,
                _stock_setup,
                rights=(*roles.BOOKKEEPING, *roles.STOCK_SETUP),
            ),
            Step("receive", _STOCK, _receive, money=True, rights=roles.RECEIVE_STOCK),
            Step("visit", _VISIT, _visit, rights=roles.DO_VISIT),
            Step(
                "approve",
                _VISIT,
                _approve,
                money=True,
                rights=roles.APPROVE_VISIT,
            ),
        ],
        answered={1, 2, 8, 9},
    )
