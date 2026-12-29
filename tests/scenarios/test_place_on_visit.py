"""On a running visit the technician says the street is wrong; the address stays
as it was until a person accepts.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_customers import points
from dotmac_customers.addresses import AddressValues, add_address
from dotmac_customers.models import CustomerAddress
from dotmac_customers.place_changes import CustomerPlaceChange
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import create_own, loaded_kinds
from dotmac_kernel.outside_switches import customer_switches
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.visit_place_link import ON
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import DISPATCH, FRONT, PLACES
from tests.scenarios.selling import an_area, new_customer
from tests.scenarios.teams import technician_in_a_team


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J17")
def test_a_place_said_on_a_visit_waits_for_a_person(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    technician = technician_in_a_team(cast, held, key)
    with cast.staff("setup", frozenset()) as ctx:
        upsert_by_key(ctx.db, ON.domain, ON.key, True, tenant_id=ctx.tenant_id)
    with cast.staff("places", PLACES) as ctx:
        an_area(ctx, held, key)
    with cast.staff("desk", FRONT) as ctx:
        scope = TenantScope(ctx.tenant_id)
        account = new_customer(ctx, "Walk", f"Elsewhere {held.run[:8]}").account
        party = account.party_id
        address = add_address(
            ctx.db,
            scope=scope,
            actor=ctx.actor.id,
            account_id=account.id,
            use_code=sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
            values=AddressValues(UUID(held.ids["area"]), "1 Wrong Road"),
        ).id
    with cast.staff("dispatch", DISPATCH) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"customer_id": str(party), "warehouse_id": ""},
        )
    visit = UUID(held.ids["visit"])
    start = datetime.now(UTC)
    with cast.staff("dispatch", DISPATCH) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(technician),
                "scheduled_start": start.isoformat(),
                "scheduled_end": (start + timedelta(hours=2)).isoformat(),
            },
        )
    with cast.outside("installer", technician) as ctx:
        carry_out(ctx, WorkOrder, "start", visit, key=f"{key}:start")
    with cast.staff("desk", FRONT) as ctx:
        asked = ctx.db.scalars(
            select(CustomerPlaceChange.id).where(
                CustomerPlaceChange.tenant_id == ctx.tenant_id,
                CustomerPlaceChange.visit_id == visit,
            )
        ).one()
    with cast.outside("installer", technician) as ctx:
        sees(ctx, "place_change", asked)
        carry_out(
            ctx,
            CustomerPlaceChange,
            "propose",
            asked,
            key=f"{key}:propose",
            values={"road": "1 Right Road", "map_point": "6.524400, 3.379200"},
        )
    with cast.staff("desk", FRONT) as ctx:
        assert ctx.db.get(CustomerAddress, address).street == "1 Wrong Road"
        carry_out(ctx, CustomerPlaceChange, "accept", asked, key=f"{key}:accept")
    with cast.staff("desk", FRONT) as ctx:
        assert ctx.db.get(CustomerAddress, address).street == "1 Right Road"

    # the customer says it themselves, from their portal; switched on here
    switches = [
        spec
        for spec, rights in customer_switches(tuple(loaded_kinds()))
        if any("place_change" in right for right in rights)
    ]
    assert switches, "no switch for places said by customers"
    for spec in switches:
        cast.switch_on(spec)
    with cast.outside("customer", party) as ctx:
        theirs = create_own(
            ctx,
            kind("place_change"),
            {"address_id": str(address), "street": "2 Own Road"},
            f"{key}:own",
        )
    with cast.staff("desk", FRONT) as ctx:
        carry_out(ctx, CustomerPlaceChange, "accept", theirs, key=f"{key}:own:yes")
    with cast.staff("desk", FRONT) as ctx:
        row = ctx.db.get(CustomerAddress, address, populate_existing=True)
        assert row.street == "2 Own Road", "their own word was not taken"
