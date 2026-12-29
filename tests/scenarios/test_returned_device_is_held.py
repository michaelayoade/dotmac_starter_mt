"""PON access case (finding N1): a device taken off a customer waits to be
cleared. It goes to nobody else, also while device control is switched off.
Once it is received back and its reset is confirmed, one new service gets it.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service as pon
from dotmac_pon_access.models import Ont
from dotmac_pon_access.service import NotCleared

from tests.scenarios.ad_to_sale import fresh
from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.first_device import gives
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.providers import switched_off
from tests.scenarios.roles import FINANCE, FRONT, NETWORK, OFFICE
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import (
    _account,
    _activate,
    _customer_at,
    _pay,
    _subscribe,
)
from tests.scenarios.service_of import make_service

OPERATOR = ("network operator", "network_operator")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J55")
def test_it_is_held_until_confirmed_clear(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    serial = f"RET{held.run[:8]}".upper()
    olt_with_ont(cast, held, f"olt-{held.run[:8]}", serial)
    assign(cast, held, serial, service)
    with cast.staff("network", NETWORK) as ctx:
        pon.take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=UUID(held.ids[serial]),
            reason="Moved out",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    with pytest.raises(NotCleared):  # its reset is not confirmed
        assign(cast, held, serial, uuid4())
    with pytest.raises(NotCleared):  # and not because control is off
        with switched_off("network_control"):
            assign(cast, held, serial, uuid4())
    with cast.staff("network", NETWORK) as ctx:
        row = ctx.db.get(Ont, UUID(held.ids[serial]))
        assert row.service_subject_ref is None, "somebody holds it"

    # control is on again: received back, which is not yet a confirmed reset
    device = UUID(held.ids[serial])

    def press(action: str, **values: str) -> None:
        with cast.acting(*OPERATOR) as ctx:
            carry_out(ctx, Ont, action, device, key=f"{key}:{action}", values=values)

    press("receive_back")
    with pytest.raises(NotCleared):
        assign(cast, held, serial, uuid4())
    # the job can't reset this one from here: a person has to look at it
    cast.run_job("network_control", "device_run")
    with pytest.raises(NotCleared):
        assign(cast, held, serial, uuid4())
    press("looked_at", why="Reset at the bench")
    cast.run_job("network_control", "device_run")

    # one new holder: another customer's service, by the press on the device
    other = fresh(held)
    for name, rights, step in (
        ("customer", FRONT, _customer_at),
        ("account", OFFICE, _account),
        ("subscribe", OFFICE, _subscribe),
        ("pay", FINANCE, _pay),
        ("activate", OFFICE, _activate),
    ):
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, other, f"{key}:other:{name}")
    second = make_service(cast, other, f"{key}:other")
    assert second != service
    held.ids["device"] = held.ids[serial]
    gives(cast, held, key, second, serial)
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(Ont, device, populate_existing=True)
        assert row.service_subject_ref == str(second), "not held by the new one"
