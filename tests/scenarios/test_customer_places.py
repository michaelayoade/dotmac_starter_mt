"""A customer's place is corrected, a second one made the main one and the old
one set out of use; a running service names the corrected place, and two
customers are changed at once.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers import points
from dotmac_customers.addresses import (
    AddressValues,
    add_address,
    change_address,
    make_main,
    set_in_use,
)
from dotmac_customers.contracts import Conflict
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount, CustomerAddress
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services import ports
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, PLACES
from tests.scenarios.selling import an_area, new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J17")
def test_a_place_is_corrected(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("places", PLACES) as ctx:
        an_area(ctx, held, key)
    with cast.staff("desk", FRONT) as ctx:
        scope, actor = TenantScope(ctx.tenant_id), UUID(ctx.actor_id)
        opened = new_customer(
            ctx,
            "Walk",
            f"Mover {held.run[:8]}",
            email=f"mover-{held.run[:8]}@example.com",
        )
        use = sorted(points.by_code(points.ADDRESS_USES_POINT))[0]
        area = UUID(held.ids["area"])
        first, second = (
            add_address(
                ctx.db,
                scope=scope,
                actor=actor,
                account_id=opened.account.id,
                use_code=use,
                values=AddressValues(area, street),
            )
            for street in ("1 Wrong Road", "2 Other Road")
        )
        change_address(
            ctx.db,
            scope=scope,
            actor=actor,
            address_id=first.id,
            values=AddressValues(area, "1 Right Road"),
        )
        make_main(ctx.db, scope=scope, actor=actor, address_id=second.id)
        set_in_use(ctx.db, scope=scope, actor=actor, address_id=first.id, in_use=False)
        ctx.db.refresh(first)
        assert first.street == "1 Right Road"
    # a place has a street
    with (
        cast.staff("desk", FRONT) as ctx,
        pytest.raises(Conflict, match="an address has a street"),
    ):
        change_address(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=UUID(ctx.actor_id),
            address_id=second.id,
            values=AddressValues(UUID(held.ids["area"]), "  "),
        )


@pytest.mark.journey("J17")
def test_a_running_service_names_the_corrected_place(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key)
    customer = UUID(held.ids["customer"])
    with cast.acting("desk", "agent") as ctx:
        held.ids["address"] = str(
            ctx.db.scalars(
                select(CustomerAddress.id).where(
                    CustomerAddress.tenant_id == ctx.tenant_id,
                    CustomerAddress.account_id == customer,
                )
            ).one()
        )
        make(
            ctx,
            held,
            f"{key}:service",
            "service",
            "service",
            given={
                "subscription": held.ids["subscription"],
                "address": held.ids["address"],
            },
        )
        act(
            ctx,
            held,
            f"{key}:installed",
            "service",
            "service",
            "installed",
            values={"why": "Installed by our technician"},
        )
    address = UUID(held.ids["address"])
    with cast.acting("desk", "agent") as ctx:
        row = ctx.db.get(CustomerAddress, address)
        change_address(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=UUID(ctx.actor_id),
            address_id=address,
            values=AddressValues(row.area_id, "1 Right Road"),
        )
    with cast.acting("desk", "agent") as ctx:
        service = ctx.db.get(ServiceInstance, UUID(held.ids["service"]))
        assert str(service.status) == "ACTIVE", service.status
        assert service.address_id == address, "the service lost its place"
        said = ports.places().label(ctx.db, ctx.tenant_id, str(address))
        assert "1 Right Road" in said, said


@pytest.mark.journey("J17")
def test_many_customers_are_changed_at_once(cast: Cast) -> None:
    held = Held()
    with cast.acting("desk", "agent") as ctx:
        both = [
            str(
                new_customer(
                    ctx,
                    "Walk",
                    f"{name} {held.run[:8]}",
                    email=f"{name.lower()}-{held.run[:8]}@example.com",
                ).account.id
            )
            for name in ("First", "Second")
        ]
    spec = LIST_SPEC
    seal = held.run.encode()
    with cast.acting("desk", "agent") as ctx:
        shown = preview_bulk(ctx, spec, "activate", both, key=seal)
        assert not shown.skipped and not shown.refused, shown.skipped
    with cast.acting("desk", "agent") as ctx:
        run_bulk(ctx, spec, shown.token, key=seal)
    with cast.acting("desk", "agent") as ctx:
        states = [
            str(ctx.db.get(CustomerAccount, UUID(one), populate_existing=True).status)
            for one in both
        ]
        assert all(state.endswith("active") for state in states), states
