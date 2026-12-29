"""The server refuses, then answers nothing, then takes the change: nothing is
shown as done until it is, and it is tried again by itself.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control.models import ChangeStatus, DeviceChange
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, login_for, run, sends_to
from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J38")
def test_a_change_the_server_refuses(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    far = StandIn()
    far.says = "refuses"
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    assert far.logins(name), "nothing was handed over"
    with cast.staff("network", NETWORK) as ctx:
        states = [row.state for row in ctx.db.scalars(select(DeviceChange))]
    assert ChangeStatus.DONE not in states, "refused, and shown as done"
    assert ChangeStatus.REFUSED in states, states
    cast.run_job("services", "run_services")
    with cast.staff("network", NETWORK | {"services.service.read"}) as ctx:
        said = ctx.db.get(ServiceInstance, service).network_problem
    assert said, "the service's page says nothing of the refused line"
    far.says = "no answer"
    run(cast, far, timedelta(days=1))
    cast.run_job("services", "run_services")
    with cast.staff("network", NETWORK | {"services.service.read"}) as ctx:
        states = [row.state for row in ctx.db.scalars(select(DeviceChange))]
        assert ChangeStatus.DONE not in states, "no answer, and shown as done"
        assert ctx.db.get(ServiceInstance, service).network_problem, "said no more"
    tried = len(far.logins(name))
    far.says = "as told"
    run(cast, far, timedelta(days=2))
    assert len(far.logins(name)) > tried, "never tried again"
    with cast.staff("network", NETWORK) as ctx:
        states = [row.state for row in ctx.db.scalars(select(DeviceChange))]
    assert ChangeStatus.DONE in states, "tried again, and never done"
    raise Missing(
        "provisioning failed, not fully played:\n"
        + "\n".join((gap("network control", "told to a person after a setting"),))
    )
