"""A router's configuration is kept, then a WireGuard peer written for it is
approved, sent and read back.

The network operator records the router and asks for its configuration; the
manager allows sending, writes the peer and approves the change. The router is
stood in where the application is given its way to the devices. Written new,
not run.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import tasks
from dotmac_network_control.models import (
    ConfigCopy,
    ConfigLine,
    DeviceAccess,
    DeviceChange,
    WireguardPeer,
)
from sqlalchemy import select

from tests.scenarios.equipment import StandIn, listed, sending_row
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast

OPERATOR = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")
KEY = base64.b64encode(bytes(range(32))).decode()
SECRET = "made-up-secret"
EXPORT = (
    "/ip address\n"
    "add address=198.51.100.1/24 interface=ether1\n"
    "/ppp secret\n"
    f"add name=walk password={SECRET}\n"
).encode()


class Router(StandIn):
    """One router: it gives its configuration and holds the rows it is told."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.kept: dict[str, bytes] = {}

    def served(self, db: Any, tenant_id: UUID) -> set[str]:
        return {
            "router.system.read.v1",
            "router.row.read.v1",
            "router.row.change.v1",
            "router.config.export.v1",
        }

    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        if capability_id != "router.row.read.v1" or "key" not in payload:
            raise LookupError("no_answer")
        held = self.rows.get((payload["resource"], payload["key"]))
        row = {"ours": True, "key": payload["key"], "fields": held}
        return {"rows": [] if held is None else [row]}

    def send(  # type: ignore[no-untyped-def]
        self,
        db,
        tenant_id,
        connection,
        capability_id,
        operation,
        step_input,
        command_id,
        secrets=None,
    ):
        ref = super().send(
            db,
            tenant_id,
            connection,
            capability_id,
            operation,
            step_input,
            command_id,
            secrets,
        )
        if operation == "row.ensure":
            where = (step_input["resource"], step_input["key"])
            self.rows[where] = dict(step_input["values"])
        return ref

    def bring(self, open_session, tenant_id, connection, capability_id, payload, **_):  # type: ignore[no-untyped-def]
        reference = f"config-{len(self.kept)}"
        self.kept[reference] = EXPORT
        return {"reference": reference, "sha256": "made-up", "bytes": len(EXPORT)}

    def brought(self, db, tenant_id, reference, *, owner):  # type: ignore[no-untyped-def]
        return self.kept[reference]

    def keep_until(self, db, tenant_id, reference, *, owner, expires_at):  # type: ignore[no-untyped-def]
        assert reference in self.kept

    def discard(self, db, tenant_id, reference, *, owner):  # type: ignore[no-untyped-def]
        self.kept.pop(reference, None)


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
def test_a_peer_reaches_the_router(cast: Cast, far: Router) -> None:
    held = Held()
    key = f"walk:{held.run}"
    name = f"wg-{held.run[:8]}"
    with listed("routeros-1"), cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:router",
            "router",
            "device_access",
            given={
                "device_ref": f"r-{held.run[:8]}",
                "reached_as": "routeros",
                "chosen": "routeros-1",
                "address": "192.0.2.20",
            },
        )
    router = UUID(held.ids["router"])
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
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(DeviceAccess, router)
        assert row.config_checked_at is not None and row.config_failed is None
        lines = ctx.db.scalars(
            select(ConfigLine.line)
            .join(ConfigCopy, ConfigCopy.id == ConfigLine.copy_id)
            .where(ConfigCopy.access_id == router)
            .order_by(ConfigLine.number)
        ).all()
        assert "add address=198.51.100.1/24 interface=ether1" in lines
        assert not any(SECRET in line for line in lines), "a password is kept"

    with cast.acting(*MANAGER) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", "routeros-1")
    with cast.acting(*MANAGER) as ctx:
        act(ctx, held, f"{key}:all", "sending", "sending", "send_all")
    with cast.acting(*MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:peer",
            "peer",
            "wireguard_peer",
            given={
                "access_id": held.ids["router"],
                "name": name,
                "interface": "wg-made-up",
                "public_key": KEY,
                "allowed_address": "198.51.100.9/32",
            },
        )
    with cast.acting(*OPERATOR) as ctx:
        peer = UUID(held.ids["peer"])
        carry_out(ctx, WireguardPeer, "wish_on", peer, key=f"{key}:on")

    def change() -> tuple[UUID, str]:
        with cast.acting(*MANAGER) as ctx:
            found = ctx.db.scalars(
                select(DeviceChange).where(DeviceChange.access_id == router)
            ).one()
            return found.id, str(found.state.value)

    # planned, and held for a person: nothing goes to the router before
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
    assert far.rows[("wireguard_peer", name)]["public-key"] == KEY
