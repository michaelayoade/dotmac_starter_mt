"""Materials for a visit: asked by the storekeeper to be taken to the
technician's van, issued there by the job after the set wait, used on the visit
and booked from the van when the visit is approved.

The clock of the waiting job is stood in for. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inventory import requests
from dotmac_inventory import settings as stock_settings
from dotmac_inventory.models import Item, StockDocument
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios import roles
from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import APPROVE_VISIT, DO_VISIT, SETUP, of
from tests.scenarios.test_equipment_is_installed import _receive, stock_setup_hired
from tests.scenarios.test_material_request import _AnHourOn, _documents
from tests.scenarios.test_stock_transfer import _held_at


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J56")
def test_materials_are_taken_to_a_visit(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.staff("setup", of(roles.STOCK_SETUP)) as ctx:
        make(ctx, held, f"{key}:van", "van", "warehouse")
        upsert_by_key(
            ctx.db,
            stock_settings.ISSUE_AFTER_HOURS.domain,
            stock_settings.ISSUE_AFTER_HOURS.key,
            "1",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("store", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")

    with cast.staff("field", of(DO_VISIT)) as ctx:
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"warehouse_id": held.ids["van"]},
        )

    def asked(who: str, role: str, once: str, to_warehouse: str) -> None:
        with cast.acting(who, role) as ctx:
            make(
                ctx,
                held,
                f"{key}:{once}",
                once,
                "material_request",
                given={
                    "warehouse": held.ids["warehouse"],
                    "to_warehouse": to_warehouse,
                    "visit_id": held.ids["visit"],
                    "project_id": "",
                    "needed_by": ctx.now.date().isoformat(),
                },
                lines={
                    "material_request_line": [
                        {"item": held.ids["item"], "quantity": "1"}
                    ]
                },
            )

    # a technician only reads stock
    with pytest.raises(ActionForbidden, match=r"^create$"):
        asked("technician", "field_technician", "no", held.ids["van"])
    # what a visit uses is booked from a van: the request says which
    # no store to deliver to
    with pytest.raises(SaidRefusal) as said:
        asked("store", "stores", "nowhere", "")
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:s0", "nowhere", "material_request", "submit")
    assert said.value.word.default == "For a visit, say which store it is delivered to."
    asked("store", "stores", "request", held.ids["van"])
    for step in ("submit", "approve"):
        with cast.acting("store", "stores") as ctx:
            act(ctx, held, f"{key}:{step}", "request", "material_request", step)

    with cast.acting("store", "stores") as ctx:
        (draft,) = _documents(ctx, "transfer", "draft")
        carry_out(ctx, StockDocument, "confirm", draft.id, key=f"{key}:confirm")
    with planted(requests, "datetime", _AnHourOn):
        cast.run_job("inventory", "inventory.match_requests")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "warehouse") == 1
        assert _held_at(ctx, held, "van") == 1, "it did not reach the van"

    with cast.staff("field", of(DO_VISIT)) as ctx:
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
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        act(ctx, held, f"{key}:approve-visit", "visit", "visit", "approve")
    with cast.acting("store", "stores") as ctx:
        assert _held_at(ctx, held, "van") == 0, "used and still in the van"
        assert _held_at(ctx, held, "warehouse") == 1, "taken twice"
