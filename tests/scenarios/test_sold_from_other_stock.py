"""A sold item handed out from stock that was not held for it (a technician's
own, on a visit) delivers the order's line and lets go of the store's hold;
returning it opens the line again.

The sold line is written as its task notes it, and the issue is made through
the port a visit uses. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import STOCK_USE, requests, sold
from dotmac_inventory.models import StockDemand, StockDocument
from dotmac_kernel.commands import Key, run_together
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.test_equipment_is_installed import _receive, stock_setup_hired


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_one_device_delivers_the_line_wherever_it_came_from(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    order_id, line_id = uuid4(), uuid4()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        ctx.db.add(
            StockDemand(
                tenant_id=ctx.tenant_id,
                order_id=order_id,
                line_id=line_id,
                item=held.ids["item"],
                quantity=Decimal(1),
            )
        )
    cast.run_job("inventory", "inventory.reserve_sold")
    work = sold.LineWork()
    with cast.acting("store", "stores") as ctx:
        tenant = ctx.tenant_id
        assert sold.held(sold.reservations(ctx.db, tenant, line_id)) == 1
        command, act = STOCK_USE.prepare(
            ctx.db,
            tenant_id=tenant,
            number=f"VM-{held.run[:8]}",
            warehouse_id=held.ids["warehouse"],
            day=ctx.now.date(),
            cause_kind="work_orders.visit",
            cause_id=uuid4(),
            lines=[
                SimpleNamespace(
                    id=uuid4(),
                    item_id=held.ids["item"],
                    quantity=Decimal(1),
                    lot_code=None,
                    serial_numbers=None,
                )
            ],
            sold_line=line_id,
        )
        run_together(ctx, [(command, act, Key("form", f"{key}:use"))])
        assert work.state(ctx.db, tenant, line_id) == "done"
        assert sold.held(sold.reservations(ctx.db, tenant, line_id)) == 0

    with cast.acting("store", "stores") as ctx:
        (issue,) = ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.movement == "issue",
            )
        ).all()
        requests.return_to_store(ctx, issue, {})
        (back,) = ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.status == "draft",
            )
        ).all()
        carry_out(ctx, StockDocument, "book", back, key=f"{key}:back")
        assert work.state(ctx.db, ctx.tenant_id, line_id) == "open"
    cast.run_job("inventory", "inventory.reserve_sold")
    with cast.acting("store", "stores") as ctx:
        assert sold.held(sold.reservations(ctx.db, ctx.tenant_id, line_id)) == 1


def test_the_plans_visit_delivers_the_routers_line(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    order_id, line_id = uuid4(), uuid4()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
        ctx.db.add(
            StockDemand(
                tenant_id=ctx.tenant_id,
                order_id=order_id,
                line_id=line_id,
                item=held.ids["item"],
                quantity=Decimal(1),
            )
        )
    cast.run_job("inventory", "inventory.reserve_sold")
    work = sold.LineWork()
    with cast.acting("store", "stores") as ctx:
        tenant = ctx.tenant_id
        assert sold.held(sold.reservations(ctx.db, tenant, line_id)) == 1
        command, act = STOCK_USE.prepare(
            ctx.db,
            tenant_id=tenant,
            number=f"VM-{held.run[:8]}",
            warehouse_id=held.ids["warehouse"],
            day=ctx.now.date(),
            cause_kind="work_orders.visit",
            cause_id=uuid4(),
            lines=[
                SimpleNamespace(
                    id=uuid4(),
                    item_id=held.ids["item"],
                    quantity=Decimal(1),
                    lot_code=None,
                    serial_numbers=None,
                )
            ],
            sold_line=uuid4(),  # the plan's line: nothing of it in stock
            sold_order=order_id,
        )
        run_together(ctx, [(command, act, Key("form", f"{key}:use"))])
        assert work.state(ctx.db, tenant, line_id) == "done"
        assert sold.held(sold.reservations(ctx.db, tenant, line_id)) == 0
