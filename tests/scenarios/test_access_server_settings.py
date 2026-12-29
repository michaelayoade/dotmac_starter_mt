"""The network operator says how an access server answers its subscribers (its
PPPoE server), the manager lets it be sent and approves, and the router holds
it. The router is stood in and reaches no equipment. Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import tasks
from dotmac_network_control.models import DeviceChange, DeviceSection
from sqlalchemy import select

from tests.scenarios.equipment import listed, sending_row
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.test_router_change_reaches_it import MANAGER, OPERATOR, Router


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def far() -> Iterator[Router]:
    before = tasks.carrier()
    router = Router()
    tasks.install_carrier(router)
    yield router
    tasks.install_carrier(before)  # type: ignore[arg-type]


@pytest.mark.journey("J28")
def test_an_access_server_is_told_how_to_answer(cast: Cast, far: Router) -> None:
    held = Held()
    key = f"walk:{held.run}"
    name = f"pppoe-{held.run[:8]}"
    wanted = {
        "values": {
            "service-name": name,
            "interface": "ether2",
            "authentication": "pap",
            "one-session-per-host": "yes",
        }
    }
    with listed("routeros-1"), cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:router",
            "router",
            "device_access",
            given={
                "device_ref": f"nas-{held.run[:8]}",
                "reached_as": "routeros",
                "chosen": "routeros-1",
                "address": "192.0.2.21",
            },
        )
    router = UUID(held.ids["router"])
    # a router is written only once its configuration is kept
    with cast.acting(*OPERATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:keep",
            "router",
            "device_access",
            "keep_configuration",
        )
    cast.run_job("network_control", "take_configurations")
    with cast.acting(*MANAGER) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", "routeros-1")
    with cast.acting(*MANAGER) as ctx:
        act(ctx, held, f"{key}:all", "sending", "sending", "send_all")

    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:setting",
            "setting",
            "device_section",
            given={
                "access_id": held.ids["router"],
                "section": f"router_row:pppoe_server:{name}",
                "wanted": json.dumps(wanted),
            },
        )

    def change() -> tuple[UUID, str]:
        with cast.acting(*MANAGER) as ctx:
            found = ctx.db.scalars(
                select(DeviceChange).where(DeviceChange.access_id == router)
            ).one()
            return found.id, str(found.state.value)

    for _ in range(2):
        cast.run_job("network_control", "device_run")
    number, state = change()
    assert state == "approval", state
    assert not far.sent, "sent before it was approved"
    with cast.acting(*MANAGER) as ctx:
        carry_out(ctx, DeviceChange, "approve", number, key=f"{key}:approve")
    for _ in range(2):
        cast.run_job("network_control", "device_run")
    assert change() == (number, "done")
    assert far.rows[("pppoe_server", name)] == wanted["values"]
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(DeviceSection, UUID(held.ids["setting"]))
        assert not row.difference, f"the router differs in {row.difference}"
