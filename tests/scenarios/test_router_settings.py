"""The network manager writes a sign-in profile and a WireGuard peer of a
router; the network operator asks for the peer to be put on the router and
takes it off again. The manager has these two rights once build/edges-last is
joined (D-1321).

Nothing reaches equipment here: a change waits until the router's configuration
is kept (`test_router_change_reaches_it.py`). The router is attached here.
Written new, not run.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import desired
from dotmac_network_control.models import DeviceSection, WireguardPeer
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.roles import SETUP
from tests.scenarios.test_ip_addresses import OPERATOR

MANAGER = ("network manager", "network_manager")
KEY = base64.b64encode(bytes(range(32))).decode()


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J28")
def test_a_routers_peer_and_a_sign_in_profile_are_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    name = f"wg-{held.run[:8]}"
    with cast.staff("setup", SETUP) as ctx:
        held.ids["box"] = str(
            desired.attach(
                ctx.db,
                tenant_id=ctx.tenant_id,
                device_ref=f"r-{held.run[:8]}",
                device_type="routeros",
                connection="routeros-1",
            )
        )
    with cast.acting(*MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:profile",
            "profile",
            "sign_in_profile",
            given={
                "name": f"Made-up profile {held.run[:6]}",
                "service_kind": "internet",
                "server_group": "made-up",
                "simultaneous_use": "1",
            },
        )
    with cast.acting(*MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:peer",
            "peer",
            "wireguard_peer",
            given={
                "access_id": held.ids["box"],
                "name": name,
                "interface": "wg-made-up",
                "public_key": KEY,
                "allowed_address": "198.51.100.9/32",
            },
        )
    peer = UUID(held.ids["peer"])

    def state() -> str:
        with cast.acting(*OPERATOR) as ctx:
            row = ctx.db.get(WireguardPeer, peer, populate_existing=True)
            return str(row.state)

    def wished() -> dict[str, Any]:
        with cast.acting(*OPERATOR) as ctx:
            part = ctx.db.scalars(
                select(DeviceSection).where(
                    DeviceSection.tenant_id == ctx.tenant_id,
                    DeviceSection.access_id == UUID(held.ids["box"]),
                    DeviceSection.section == f"router_row:wireguard_peer:{name}",
                )
            ).one()
            return json.loads(part.wanted)

    with cast.acting(*OPERATOR) as ctx:
        assert "wish_on" in pressable(ctx, "wireguard_peer", peer)
        assert "wish_off" not in pressable(ctx, "wireguard_peer", peer)
        carry_out(ctx, WireguardPeer, "wish_on", peer, key=f"{key}:on")
    assert state() == "on"
    asked = wished()["values"]
    assert asked["public-key"] == KEY, asked
    with cast.acting(*OPERATOR) as ctx:
        left = pressable(ctx, "wireguard_peer", peer)
        assert "wish_on" not in left and "wish_off" in left, left
        carry_out(ctx, WireguardPeer, "wish_off", peer, key=f"{key}:off")
    assert state() == "off"
    assert wished() == {"absent": True}
