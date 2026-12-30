"""Stock bought at two prices and issued: first in, first out leaves the later
price, the average leaves the average. The daily job marks the low level and
tells who the rule names, the valuation, ageing and movement reports run, and
the valuation agrees with the stock account. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_inventory.models import StockLevel
from dotmac_inventory.notices import LOW_STOCK
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.models import PartyRoleGrant, Role
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.figures import reports_for, run_report
from dotmac_template_studio.notice_service import default_rule, save_rule
from dotmac_template_studio.notices import installed_channels
from sqlalchemy import select, text

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import RECEIVE_STOCK, SETUP, STOCK_SETUP, of

_UNUSED = ("lot", "lot_code", "serial", "serial_numbers", "place", "reservation")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E38")
def test_first_in_first_out(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    keeper = SETUP | of(STOCK_SETUP) | {"inventory.stock_level.change"}
    watcher = cast.person("stock watcher")
    with cast.admin.begin() as connection:
        connection.execute(
            text("UPDATE parties SET email = 'kit@example.test' WHERE id = :p"),
            {"p": watcher},
        )
    with cast.staff("setup", keeper) as ctx:
        role = ctx.db.scalars(
            select(Role).where(Role.tenant_id == ctx.tenant_id, Role.slug == "admin")
        ).one_or_none()
        if role is None:
            role = Role(tenant_id=ctx.tenant_id, slug="admin", name="Administrator")
            ctx.db.add(role)
            ctx.db.flush()
        ctx.db.add(
            PartyRoleGrant(tenant_id=ctx.tenant_id, party_id=watcher, role_id=role.id)
        )
        save_rule(
            ctx.db,
            ctx.tenant_id,
            LOW_STOCK,
            replace(default_rule(LOW_STOCK), roles=("admin",)),
            channels=installed_channels(),
            actor_party_id=ctx.actor.id,
        )
    with cast.staff("setup", keeper) as ctx:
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
            given={"costing_method": "fifo"},
        )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
        make(
            ctx,
            held,
            f"{key}:averaged",
            "averaged",
            "item",
            given={"costing_method": "weighted_average"},
        )
        make(
            ctx,
            held,
            f"{key}:level",
            "level",
            "stock_level",
            given={
                "item": held.ids["item"],
                "warehouse": held.ids["warehouse"],
                "reorder_at": "1",
            },
        )

    def move(
        name: str, kind: str, quantity: str, cost: str, of_item: str = "item"
    ) -> None:
        line = {
            "item": held.ids[of_item],
            "quantity": quantity,
            "unit_cost": cost,
            **dict.fromkeys(_UNUSED, ""),
        }
        incoming = kind == "receipt"
        with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "stock_movement",
                given={
                    "movement": kind,
                    "happened_on": ctx.now.date().isoformat(),
                    "to_warehouse": held.ids["warehouse"] if incoming else "",
                    "from_warehouse": "" if incoming else held.ids["warehouse"],
                },
                lines={"stock_movement_line": [line]},
            )
            act(ctx, held, f"{key}:{name}:book", name, "stock_movement", "book")

    move("cheap", "receipt", "2", "50.00")
    move("dear", "receipt", "2", "80.00")
    move("out", "issue", "3", "")
    move("cheap-averaged", "receipt", "2", "50.00", "averaged")
    move("dear-averaged", "receipt", "2", "80.00", "averaged")
    move("out-averaged", "issue", "3", "", "averaged")
    cast.run_job("inventory", "inventory.stock_levels")

    reader = frozenset({"accounting.account.read"})
    with cast.staff("accounts", reader) as ctx:
        # first in: two at 50 and one at 80 left (180), one at 80 stays
        # average: three at 65 left (195), one at 65 stays
        assert balance(ctx, held.ids["own:cost_account"]) == Decimal("375.00")
        assert balance(ctx, held.ids["own:stock_account"]) == Decimal("145.00")
        level = ctx.db.get(StockLevel, UUID(held.ids["level"]))
        assert level.low and level.low_since, "one left is not marked low"
    with cast.acting("manager", "head_of_finance") as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item.shape for item in reports_for(viewer)}
        for code in (
            "inventory.value_on_day",
            "inventory.valuation",
            "inventory.ageing",
            "inventory.movements_by_month",
            "inventory.day_book",
        ):
            figures = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=offered[code],
                now=datetime.now(UTC),
            )
            assert figures.rows, code
            if code == "inventory.valuation":
                # the tie-out: what the stock is worth is what the books say
                worth = sum(Decimal(str(row[-1])) for row in figures.rows)
                assert worth == Decimal("145.00"), figures.rows
        told = ctx.db.scalars(
            select(CommunicationDispatch.address).where(
                CommunicationDispatch.tenant_id == ctx.tenant_id
            )
        ).all()
        assert "kit@example.test" in told, "nobody was told the stock is low"
