"""Cut off and restore, beyond the money: what a non-payer gets at the sign-in
server, keeping a customer on for a few days although unpaid, and a hold by
staff that is shown before it is pressed.

The days are passed and the server is a stand-in, as in the walk of an unpaid
invoice. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.list_bulk import preview_bulk
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control.models import DeviceAccess
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from app.example import service_wiring
from tests.scenarios.equipment import StandIn, login_for, on, run, sends_to
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, Missing, act, gap, kind
from tests.scenarios.people import Cast
from tests.scenarios.service_of import make_service
from tests.scenarios.test_overdue_and_cut_off import chase, chasing_on


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J38")
def test_cut_off_kept_on_and_held(cast: Cast) -> None:
    # a stand-in: the company is charging, so non-payment may switch off
    with planted(service_wiring, "charging_on", lambda *_: True):
        _walk(cast)


def _walk(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid", service=True)
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    service = make_service(cast, held, key)
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    assert on(far.logins(name)[-1])
    chasing_on(cast)

    def told() -> bool:
        cast.run_job("services", "run_services")
        run(cast, far)
        return on(far.logins(name)[-1])

    def status() -> str:
        with cast.acting("operator", "network_operator") as ctx:
            row = ctx.db.get(ServiceInstance, service)
            return str(row.status.value)

    def press(step: str, **values: str) -> None:
        with cast.acting("operator", "network_operator") as ctx:
            act(
                ctx,
                held,
                f"{key}:{step}",
                "service",
                "service",
                step,
                values=values or None,
            )

    # the company sends non-payers to a message page; with no router read and
    # found ready they are refused instead, and the login says why
    with cast.acting("manager", "network_manager") as ctx:
        act(
            ctx,
            held,
            f"{key}:nonpayers",
            "sending:radius-1",
            "sending",
            "nonpayers",
            values={"choice": "message_page"},
        )
    chase(cast, 10)
    chase(cast, 20)
    assert not told(), "not paid, and still on at the server"
    assert far.logins(name)[-1]["policy_code"] == "reject"
    with cast.acting("manager", "network_manager") as ctx:
        why = ctx.db.scalars(select(DeviceAccess.message_page_said)).one()
        assert why, "refused instead of the page, with no reason"

    until = (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    kept = {"why": "Promised to pay on Friday", "until": until}
    # an agent may not keep them on
    with (
        pytest.raises(ActionForbidden, match=r"^override$"),
        cast.acting("agent", "agent") as ctx,
    ):
        act(ctx, held, f"{key}:no", "service", "service", "override", values=kept)
    press("override", **kept)
    assert told(), "kept on, and still off"
    press("end_override")
    assert not told(), "no longer kept on, and still on"

    spec = kind("service").kind.declared.spec
    with cast.acting("operator", "network_operator") as ctx:
        shown = preview_bulk(
            ctx,
            spec,
            "hold",
            [str(service)],
            key=held.run.encode(),
            values={"why": "Abuse report"},
        )
        assert shown.lines, "what the hold would do is not shown"
    press("hold", why="Abuse report")
    press("release_hold")
    assert status() == "suspended", "released, but the invoice is still unpaid"
    raise Missing(
        "cut off and restore, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "collections",
                    "a non-payer sent to the message page is not walked: stops on "
                    "non-payment are not offered, so nobody can switch them on",
                ),
                gap(
                    "network",
                    "stopping for non-payment isn't offered yet (STOPS_READY: "
                    "D-537, D-563, D-564, D-567, D-568)",
                ),
                gap(
                    "billing",
                    "a service is charged by the product itself: "
                    "charging can't be switched on yet",
                ),
            )
        )
    )
