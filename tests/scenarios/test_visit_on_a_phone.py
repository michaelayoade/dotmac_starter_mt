"""A visit from the technician's phone: material used and partly taken back, a
photo nobody else sees until staff show it to the customer, and the address
that opens the phone's map. Written new, not run.
"""

from __future__ import annotations

from base64 import b64decode
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inventory.models import Item
from dotmac_kernel.doctype_resource import (
    mark_staff_file,
    own_files_open,
    own_mark_audiences,
    resource_of,
    send,
    tell_own_file,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.day import visit_route
from dotmac_work_orders.field import pictures_on
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import (
    APPROVE_VISIT,
    DISPATCH,
    DO_VISIT,
    RECEIVE_STOCK,
    SETUP,
    STOCK_SETUP,
    of,
)
from tests.scenarios.teams import technician_in_a_team
from tests.scenarios.test_stock_transfer import _held_at

_VISIT = "work_orders.visit"
#: One white pixel.
_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N"
    "70a4AAAAAElFTkSuQmCC"
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _add_photo(ctx: ListContext, visit_id: UUID) -> UUID:
    """What the portal's attach does."""
    road, item = record_files_road(), resource_of(_VISIT)
    assert road is not None and road.add is not None and item is not None

    def theirs(lock: bool) -> None:
        own_files_open(ctx, item, visit_id, lock=lock)

    theirs(False)
    made = road.add(ctx, item.code, visit_id, [_PNG], theirs)
    tell_own_file(ctx, item, visit_id, made, added=True)
    return made


def _files(ctx: ListContext, visit_id: UUID) -> set[UUID]:
    road = record_files_road()
    assert road is not None
    return {file_id for file_id, _ in road.named(ctx, _VISIT, visit_id)}


@pytest.mark.journey("J52")
def test_a_visit_from_the_phone(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    technician = technician_in_a_team(cast, held, key)
    customer = cast.person("customer")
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
        make(ctx, held, f"{key}:item", "item", "item")
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")
        item = ctx.db.get(Item, UUID(held.ids["item"]))
        assert item is not None
        sku = item.sku
    unused = dict.fromkeys(("lot", "lot_code", "serial", "place", "reservation"), "")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        line = {
            "item": held.ids["item"],
            "quantity": "3",
            "unit_cost": "50.00",
            "serial_numbers": "",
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
    with cast.staff("dispatch", of(DISPATCH, DO_VISIT)) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "customer_id": str(customer),
                "warehouse_id": held.ids["warehouse"],
                "address": "1 Made-up Road",
            },
        )
        when = {
            "installer": str(technician),
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
    visit = UUID(held.ids["visit"])
    with cast.outside("installer", technician) as ctx:
        sees(ctx, "visit", visit)
        for step, values in (
            ("start", {}),
            ("use_material", {"item_code": sku, "quantity": "3"}),
            ("take_back", {"material": "1", "how_many": "1"}),
            ("use_material", {"item_code": sku, "quantity": "1"}),
            ("take_back", {"material": "2"}),  # the whole line
        ):
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}", values=values)
        photo = _add_photo(ctx, visit)
        assert photo in _files(ctx, visit)
        resource = resource_of(_VISIT)
        assert resource is not None
        assert own_mark_audiences(ctx, resource) == (), "off until switched on"
        address = visit_route(ctx, visit).figures[0][1]
        assert getattr(address, "href", "").startswith("geo:0,0?q=1%20Made-up")
        carry_out(ctx, WorkOrder, "complete", visit, key=f"{key}:done", values={})
    with cast.outside("customer", customer) as ctx:
        assert photo not in _files(ctx, visit), "a photo nobody marked is shown"
    with cast.staff("dispatch", of(DISPATCH, DO_VISIT)) as ctx:
        assert pictures_on(ctx.db, ctx.tenant_id, visit) == 1
        resource = resource_of(_VISIT)
        assert resource is not None
        mark_staff_file(ctx, resource, visit, photo, "customer", True)
    with cast.outside("customer", customer) as ctx:
        assert photo in _files(ctx, visit)
    # the visit changes hands: the mark goes in that save
    other = cast.person("another customer")
    with cast.staff("dispatch", of(DISPATCH, DO_VISIT)) as ctx:
        # what the form posts and the API takes
        resource = resource_of(_VISIT)
        assert resource is not None
        version = resource.kind.declared.spec.version
        assert version is not None and version.read is not None
        send(
            ctx,
            resource,
            "change",
            str(visit),
            {"customer_id": str(other)},
            version.read(ctx, str(visit)),
            key=f"{key}:other-customer",
        )
    with cast.outside("customer", other) as ctx:
        assert photo not in _files(ctx, visit), "the old customer's mark stayed"
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        assert _held_at(ctx, held, "warehouse") == 1, "two used, one taken back"
