"""The network operator pings and traces from a customer's router and has its
settings read again; the network manager loads new firmware onto it, from an
image the administrator recorded.

The ACS is a stand-in: nothing is sent to equipment. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import settings, tasks
from dotmac_network_control.models import (
    DeviceAccess,
    DeviceRestart,
    DeviceSection,
)
from sqlalchemy import select

from tests.scenarios.equipment import listed, sending_row
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_own_wifi_in_portal import Acs

OPERATOR = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")
ADMIN = ("the administrator", "admin")
DESK = ("desk", "agent")
HOST = "example.com"
PING = "Device.IP.Diagnostics.IPPing."
TRACE = "Device.IP.Diagnostics.TraceRoute."
VERSION = "Device.Made.Up.SoftwareVersion"
CHECKSUM = "a" * 64


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def far() -> Iterator[Acs]:
    before = tasks.carrier()
    stand_in = Acs()
    tasks.install_carrier(stand_in)
    yield stand_in
    tasks.install_carrier(before)  # type: ignore[arg-type]


@pytest.mark.journey("J26")
@pytest.mark.usefixtures("app_key")
def test_a_router_is_checked_and_updated_from_afar(cast: Cast, far: Acs) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serial = f"RTR{held.run[:8]}".upper()
    remote = f"made-up-{held.run[:8]}"
    # what the router holds: it can ping and trace, and says its version
    far.values.update(
        {
            f"{PING}DiagnosticsState": "None",
            f"{TRACE}DiagnosticsState": "None",
            VERSION: "1.0",
        }
    )
    with cast.acting(*ADMIN) as ctx:
        for spec, value in (
            (settings.DEVICE_CHECKS, True),
            (settings.DEVICE_CHECK_TARGETS, HOST),
            (settings.DEVICE_FIRMWARE, True),
            (settings.FIRMWARE_FROM_HOUR, 0),
            (settings.FIRMWARE_UNTIL_HOUR, 0),
            (settings.WIFI_NAME_PARAMETERS, "Device.Made.Up.WiFi.SSID"),
        ):
            upsert_by_key(
                ctx.db,
                settings.NETWORK_DOMAIN,
                spec.key,
                value,
                tenant_id=ctx.tenant_id,
            )
    with cast.acting(*MANAGER) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", "acs-1")
    with cast.acting(*MANAGER) as ctx:
        act(ctx, held, f"{key}:all", "sending", "sending", "send_all")
    for name, code, given in (
        (
            "device",
            "customer_device",
            {
                "device_kind": "router",
                "serial_number": serial,
                "vendor_family": "Made",
            },
        ),
        (
            "access",
            "device_access",
            {
                "device_ref": serial,
                "reached_as": "acs",
                "chosen": "acs-1",
                "remote_ref": remote,
            },
        ),
    ):
        with listed("acs-1"), cast.acting(*OPERATOR) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)
    record = UUID(held.ids["access"])

    def job() -> None:
        cast.run_job("network_control", "device_run")

    def press(who: tuple[str, str], action: str, step: str, **values: str) -> None:
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                DeviceAccess,
                action,
                record,
                key=f"{key}:{step}",
                values=values,
            )

    def asked(what: str) -> tuple[str, str | None]:
        with cast.acting(*OPERATOR) as ctx:
            row = ctx.db.scalars(
                select(DeviceRestart).where(
                    DeviceRestart.tenant_id == ctx.tenant_id,
                    DeviceRestart.access_id == record,
                    DeviceRestart.what == what,
                )
            ).one()
            return str(row.state), row.answer

    # nothing is wished on it yet, so there is nothing to read again
    with pytest.raises(ActionRefused, match=r"refused\.cannot_act"):
        press(OPERATOR, "look_now", "look-early")

    # an address inside a home or a company is never pinged
    with pytest.raises(ActionRefused, match=r"refused\.check"):
        press(OPERATOR, "ping", "ping-private", target="192.168.1.1")
    press(OPERATOR, "ping", "ping", target=HOST)
    with pytest.raises(ActionRefused, match=r"refused\.check"):
        press(OPERATOR, "traceroute", "trace-early", target=HOST)
    job()
    assert far.values[f"{PING}Host"] == HOST, "the router is not told what to ping"
    far.values.update(
        {
            f"{PING}DiagnosticsState": "Complete",
            f"{PING}SuccessCount": "4",
            f"{PING}FailureCount": "0",
            f"{PING}AverageResponseTime": "12",
        }
    )
    job()
    state, found = asked("ping")
    assert state == "done", state
    assert found == "SuccessCount: 4\nFailureCount: 0\nAverageResponseTime: 12"

    press(OPERATOR, "traceroute", "trace", target=HOST)
    job()
    far.values.update(
        {
            f"{TRACE}DiagnosticsState": "Complete",
            f"{TRACE}RouteHopsNumberOfEntries": "2",
            f"{TRACE}RouteHops.1.Host": "192.0.2.1",
            f"{TRACE}RouteHops.2.Host": "198.51.100.1",
        }
    )
    job()
    state, found = asked("traceroute")
    assert state == "done", state
    assert found == "1. 192.0.2.1\n2. 198.51.100.1", found

    def looked() -> Any:
        with cast.acting(*OPERATOR) as ctx:
            return ctx.db.scalars(
                select(DeviceSection.seen_at).where(
                    DeviceSection.tenant_id == ctx.tenant_id,
                    DeviceSection.access_id == record,
                )
            ).all()

    # the desk changes the Wi-Fi name; the operator has it read again
    press(DESK, "wifi_name", "name", name="made-up-home-net")
    job()
    job()
    before = looked()
    press(OPERATOR, "look_now", "look")
    job()
    after = looked()
    assert after and all(after), "the router is not read"
    assert after != before, "not read again when asked"

    with cast.acting(*ADMIN) as ctx:
        make(
            ctx,
            held,
            f"{key}:firmware",
            "firmware",
            "device_firmware",
            given={
                "name": f"Made-up firmware {held.run[:6]}",
                "file_name": "made-up-2.bin",
                "sha256": CHECKSUM,
                "version": "2.0",
                "version_path": VERSION,
            },
        )
    press(
        MANAGER,
        "load_firmware",
        "load",
        firmware=held.ids["firmware"],
        why="A fault is fixed in it",
    )
    job()
    (order,) = [body for _, done, body in far.sent if done == "firmware.download"]
    assert order["device"] == remote, order
    assert order["file_name"] == "made-up-2.bin" and order["sha256"] == CHECKSUM
    assert (order["expect_version"], order["wish_version"]) == ("1.0", "2.0")
    job()
    assert asked("firmware")[0] == "done"
