"""The network's records: a site, a router at it and a VLAN are entered; the
router is archived and the site retired. On a second router's own page the
network manager has it watched, writes down how it is reached and holds an
address for it, each another module's record.

Stand-in, for the integrator's list of connections only (the connection chosen
for the router is set up). The range the address is held in is made by typed
rights, as set-up. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_ipam.models import IPv4Address
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control.models import DeviceAccess
from dotmac_network_observability.models import WatchedDevice
from sqlalchemy import select

from tests.scenarios.equipment import listed
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast

_MANAGER = ("network manager", "network_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J28")
def test_the_network_records_are_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    code = held.run[:6]
    with cast.acting(*_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:site",
            "site",
            "network_site",
            given={"code": f"s-{code}", "name": "Made-up mast", "site_kind": "pop"},
        )
    with cast.acting(*_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:router",
            "router",
            "network_device",
            given={
                "site_id": held.ids["site"],
                "code": f"r-{code}",
                "name": "Made-up router",
                "kind": "router",
                "management_identity": f"mgmt-{code}",
            },
        )
    with cast.acting(*_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:vlan",
            "vlan",
            "vlan",
            given={"vlan_id": "100", "name": f"v-{code}", "purpose": "customer"},
        )
    # a site with a device stays
    with (
        cast.acting(*_MANAGER) as ctx,
        pytest.raises(ActionRefused, match=r"network_inventory\.refused\.in_use"),
    ):
        on = {"on": ctx.now.date().isoformat()}
        act(ctx, held, f"{key}:early", "site", "network_site", "retire", values=on)
    with cast.acting(*_MANAGER) as ctx:
        why = {"why": "Replaced"}
        act(
            ctx,
            held,
            f"{key}:archive",
            "router",
            "network_device",
            "archive",
            values=why,
        )
    with cast.acting(*_MANAGER) as ctx:
        on = {"on": ctx.now.date().isoformat()}
        act(ctx, held, f"{key}:retire", "site", "network_site", "retire", values=on)
    with (
        pytest.raises(ActionRefused) as said,
        cast.acting(*_MANAGER) as ctx,
    ):
        on = {"on": ctx.now.date().isoformat()}
        act(ctx, held, f"{key}:twice", "site", "network_site", "retire", values=on)
    assert said.value.word.default == "This is already retired"
    _linked_from_the_record(cast, held, code)


def _linked_from_the_record(cast: Cast, held: Held, code: str) -> None:
    key = f"walk:{held.run}:linked"
    made = (
        (
            "linked site",
            "network_site",
            {"code": f"l-{code}", "name": "Second mast", "site_kind": "pop"},
        ),
        (
            "linked router",
            "network_device",
            {
                "code": f"x-{code}",
                "name": "Second router",
                "kind": "router",
                "management_identity": f"mgmt-x-{code}",
            },
        ),
    )
    for name, record, given in made:
        if record == "network_device":
            given = given | {"site_id": held.ids["linked site"]}
        with cast.acting(*_MANAGER) as ctx:
            make(ctx, held, f"{key}:{name}", name, record, given=given)
    with cast.acting(*_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:range",
            "range",
            "ip_range",
            given={
                "name": f"Made-up range {code}",
                "cidr": "198.51.100.0/28",
                "purpose": "management",
                "ip_version": "ipv4",
                "site_ref": held.ids["linked site"],
                "gateway": "",
                "notes": "",
            },
        )
    presses = (
        ("watch", {}),
        (
            "manage",
            {"reached_as": "routeros", "connection": "routeros-1", "address": ""},
        ),
        ("give_address", {"range": held.ids["range"], "address": "198.51.100.5"}),
    )
    for action, values in presses:
        with listed("routeros-1"), cast.acting(*_MANAGER) as ctx:
            act(
                ctx,
                held,
                f"{key}:{action}",
                "linked router",
                "network_device",
                action,
                values=values,
            )
    with cast.acting(*_MANAGER) as ctx:
        device = f"x-{code}"
        watched = ctx.db.scalars(
            select(WatchedDevice.id).where(WatchedDevice.device_ref == device)
        ).all()
        assert len(watched) == 1, "watched from its record, and not watched"
        reached = ctx.db.scalars(
            select(DeviceAccess.connection).where(DeviceAccess.device_ref == device)
        ).all()
        assert reached == ["routeros-1"]
        (held_for,) = ctx.db.scalars(
            select(IPv4Address.device_ref).where(IPv4Address.address == "198.51.100.5")
        ).all()
        assert str(held_for) == held.ids["linked router"]
