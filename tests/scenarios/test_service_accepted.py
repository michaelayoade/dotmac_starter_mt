"""A new service waits for customer care, where the company wants it: care adds
a second service, says it needs attention and why, says it is solved and accepts
it. The login of the new service goes to the sign-in server with the server
group of the profile the network manager wrote for internet logins. The network
operator then records the customer's router and gives it to the new service. A
service that started before is not made to wait.

The sign-in server is a stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.acceptance import NEW_SERVICES_WAIT
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.first_device import gives
from tests.scenarios.internet_service import internet_service, login_of
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.selling import _activate, _subscribe

_CARE = ("desk", "agent")
_WHY = "The router is still in the box"
_GROUP = "made-up-homes"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J24")
def test_care_accepts_a_new_service(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    sends_to(cast, held, key, "radius-1")
    first = internet_service(cast, held, key)
    far = StandIn()

    def stands(service: UUID) -> tuple[str | None, str | None, set[str]]:
        with cast.acting(*_CARE) as ctx:
            row = ctx.db.get(ServiceInstance, service)
            assert row is not None
            state = None if row.acceptance is None else str(row.acceptance)
            return (
                state,
                row.acceptance_words,
                pressable(ctx, "service", service)
                & {"accept", "needs_attention", "solved"},
            )

    assert stands(first)[0] is None, "a service waits though nobody asked for that"
    with cast.acting("the administrator", "admin") as ctx:
        upsert_by_key(
            ctx.db,
            NEW_SERVICES_WAIT.domain,
            NEW_SERVICES_WAIT.key,
            True,
            tenant_id=ctx.tenant_id,
        )
    # what every internet login is to carry to the sign-in server
    with cast.acting("network manager", "network_manager") as ctx:
        make(
            ctx,
            held,
            f"{key}:profile",
            "profile",
            "sign_in_profile",
            given={
                "name": f"Made-up homes {held.run[:6]}",
                "service_kind": "internet",
                "server_group": _GROUP,
            },
        )
    for name in ("subscription", "service"):
        held.ids.pop(name, None)
        held.sent.pop(name, None)
    with cast.acting(*_CARE) as ctx:
        _subscribe(ctx, held, f"{key}:second")
    with cast.acting(*_CARE) as ctx:
        _activate(ctx, held, f"{key}:second:activate")
    cast.run_job("services", "run_services")
    with cast.acting(*_CARE) as ctx:
        second = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()
    assert stands(second) == ("waiting", None, {"accept", "needs_attention"})
    assert stands(first)[0] is None, "one that ran already is made to wait"

    def press(action: str, **values: str) -> None:
        with cast.acting(*_CARE) as ctx:
            carry_out(
                ctx,
                ServiceInstance,
                action,
                second,
                key=f"{key}:{action}",
                values=values,
            )

    press("needs_attention", why=_WHY)
    assert stands(second) == ("needs_attention", _WHY, {"solved"})
    press("solved", why="Fitted today")
    assert stands(second) == ("waiting", "Fitted today", {"accept", "needs_attention"})
    press("accept", note="Seen working")
    assert stands(second) == ("accepted", "Seen working", set())

    cast.run_job("services", "run_services")
    run(cast, far)
    with cast.acting("network operator", "network_operator") as ctx:
        username = login_of(ctx, second).username
    sent = far.logins(username)
    assert sent and on(sent[-1]), "the sign-in server isn't told of the new login"
    told = {(one["key"], one["value"]) for one in sent[-1]["attributes"]}
    assert ("profile_group", _GROUP) in told, told

    serial = f"RTR{held.run[:8]}".upper()
    with cast.acting("network operator", "network_operator") as ctx:
        make(
            ctx,
            held,
            f"{key}:device",
            "device",
            "customer_device",
            given={
                "device_kind": "router",
                "serial_number": serial,
                "vendor_family": "Made",
            },
        )
    gives(cast, held, key, second, serial)
