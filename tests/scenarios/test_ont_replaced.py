"""A customer's ONT is replaced: the new one goes to the same service and the
old one is taken back. The old one reset and back in stock is
test_device_through_the_acs's.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access.models import Ont
from dotmac_pon_access.service import SWAPPED_EVENT, swap_device
from dotmac_services.events import device_swapped
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J25", "J55")
def test_an_ont_is_replaced(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    old, new = f"OLD{held.run[:8]}".upper(), f"NEW{held.run[:8]}".upper()
    olt_with_ont(cast, held, f"olt-{held.run[:8]}", old, new)
    assign(cast, held, old, service)
    with cast.staff("network", NETWORK) as ctx:
        swap_device(
            ctx.db,
            tenant_id=ctx.tenant_id,
            old_id=UUID(held.ids[old]),
            serial_number=new,
            reason="Broken",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    # the relay's work, done here: the services module hears of the swap
    with cast.staff("relay", frozenset()) as ctx:
        (event,) = ctx.db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == SWAPPED_EVENT)
        ).all()
        device_swapped(event, ctx.db)
    cast.run_job("services", "run_services")
    with cast.staff("network", NETWORK) as ctx:
        gone = ctx.db.get(Ont, UUID(held.ids[old]))
        came = ctx.db.get(Ont, UUID(held.ids[new]))
        assert gone.service_subject_ref != str(service), "the old one still has it"
        assert came.service_subject_ref == str(service), "the new one has no service"
        row = ctx.db.get(ServiceInstance, service)
        assert str(row.device_ref).upper() == new, "the service names the old device"
