"""The company sends non-payers to a message page. That needs each router's own
rules to hold them there, so the routers are read: one has no redirect and its
page says so, the other lacks nothing.

The routers are stood in where the application is given its way to the devices.
A non-payer sent to the page is not walked: nobody can switch stops on for
non-payment yet. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import tasks
from dotmac_network_control.models import DeviceAccess

from tests.scenarios.browser import browsers, said
from tests.scenarios.equipment import StandIn, listed, sending_row
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.staff_browser import signs_in

OPERATOR = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")
#: The list the routers' rules name, as the setting is at the start.
BLOCKED = "suspended"
_REDIRECT = {"chain": "dstnat", "action": "dst-nat", "src-address-list": BLOCKED}
_DROP = {
    "chain": "forward",
    "action": "drop",
    "src-address-list": BLOCKED,
    "dst-address-list": "!pay-pages",
}


class Routers(StandIn):
    """Two routers: ``bare`` has the block and no redirect."""

    def __init__(self, bare: str) -> None:
        super().__init__()
        self.bare = bare
        self.asked: list[str] = []

    def served(self, db: Any, tenant_id: UUID) -> set[str]:
        return {"router.system.read.v1", "router.row.read.v1"}

    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        if capability_id != "router.row.read.v1":
            raise LookupError("no_answer")
        address = payload["device_address"]
        self.asked.append(address)
        if payload["resource"] == "firewall_filter":
            rows = [_DROP]
        else:
            rows = [] if address == self.bare else [_REDIRECT]
        return {"rows": [{"fields": row, "left_out": []} for row in rows]}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.fixture
def routers() -> Iterator[Routers]:
    before = tasks.carrier()
    far = Routers(bare="192.0.2.11")
    tasks.install_carrier(far)
    yield far
    tasks.install_carrier(before)  # type: ignore[arg-type]


@pytest.mark.journey("J38")
def test_a_router_is_read_for_the_message_page(
    cast: Cast, own_address: None, routers: Routers
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    for name, address in (("ready", "192.0.2.10"), ("bare", routers.bare)):
        with listed("routeros-1"), cast.acting(*OPERATOR) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "device_access",
                given={
                    "device_ref": f"{name}-{held.run[:8]}",
                    "reached_as": "routeros",
                    "chosen": "routeros-1",
                    "address": address,
                },
            )

    def row(name: str) -> tuple[bool, str]:
        with cast.acting(*MANAGER) as ctx:
            found = ctx.db.get(DeviceAccess, UUID(held.ids[name]))
            read = found.message_page_checked_at is not None
            return read, found.message_page_missing or ""

    # a company that sends nobody to the page has no router read for it
    cast.run_job("network_control", "device_run")
    assert not routers.asked, routers.asked
    assert row("ready") == (False, "")

    with cast.acting(*MANAGER) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", "radius-1")
    with cast.acting(*MANAGER) as ctx:
        act(
            ctx,
            held,
            f"{key}:nonpayers",
            "sending",
            "sending",
            "nonpayers",
            values={"choice": "message_page"},
        )
    cast.run_job("network_control", "device_run")
    assert row("ready") == (True, "")
    assert row("bare") == (True, "no redirect to the message page")

    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, "manager screen", "network_manager")
        bare = office.open(f"/admin/records/device_access/{held.ids['bare']}")
        assert said(bare, "no redirect to the message page")
        ready = office.open(f"/admin/records/device_access/{held.ids['ready']}")
        assert said(ready, "Read for the message page")
        assert not said(ready, "no redirect to the message page")
