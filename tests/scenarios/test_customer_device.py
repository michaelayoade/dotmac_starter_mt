"""The network operator restarts a customer's device and resets it to factory
settings; customer service changes its Wi-Fi name. Neither may do the other's.

The device and the server in front of it are stand-ins: nothing is sent to
equipment. The device is known and its values are named by the company's
settings, which are set up here. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import desired, settings
from dotmac_network_control.models import DeviceAccess

from tests.scenarios.equipment import SENDS, StandIn, run, sending_row
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, pressable
from tests.scenarios.roles import SETUP
from tests.scenarios.test_ip_addresses import OPERATOR
from tests.test_integration_organisation_pg import _activate, _key

DESK = ("desk", "agent")
NAME_PATH = "Device.Made.Up.WiFi.SSID"
NEW_NAME = "made-up-home-net"


class _Acs(StandIn):
    """The stand-in, answering where a device is and keeping the sealed values
    it was handed apart from the rest, as the server receives them."""

    def __init__(self) -> None:
        super().__init__()
        self.handed: list[str] = []

    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        if capability_id == "acs.device.find.v1":
            return {"devices": [{"last_boot": "made-up", "last_bootstrap": "made-up"}]}
        return super().read(open_session, tenant_id, connection, capability_id, payload)

    def send(self, *args: Any, **kwargs: Any) -> str:
        secrets = args[7] if len(args) > 7 else kwargs.get("secrets")
        self.handed += list((secrets or {}).values())
        return super().send(*args, **kwargs)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """A made-up key, to seal what is kept of a device."""
    key = _key("ak-walk")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@pytest.mark.journey("J26")
def test_a_customers_device_is_managed_from_afar(cast: Cast, app_key: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    device, remote = f"cpe-{held.run[:8]}", f"made-up-{held.run[:8]}"
    far = _Acs()
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            settings.NETWORK_DOMAIN,
            settings.RESET_PROBE.key,
            "Device.Made.Up.Probe",
            tenant_id=ctx.tenant_id,
        )
        held.ids["device"] = str(
            desired.attach(
                ctx.db,
                tenant_id=ctx.tenant_id,
                device_ref=device,
                device_type="acs",
                connection="acs-1",
                remote_ref=remote,
            )
        )
    with cast.staff("sending", SENDS) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", "acs-1")
    with cast.staff("sending", SENDS) as ctx:
        act(ctx, held, f"{key}:all", "sending", "sending", "send_all")
    record = UUID(held.ids["device"])

    # each has their own buttons; nobody is given who is in the home
    with cast.acting(*OPERATOR) as ctx:
        theirs = pressable(ctx, "device_access", record)
        assert {"reboot", "factory_reset"} <= theirs, theirs
        assert "connected_devices" not in theirs and "wifi_name" not in theirs
    with cast.acting(*DESK) as ctx:
        theirs = pressable(ctx, "device_access", record)
        assert "wifi_name" in theirs, theirs
        assert not {"reboot", "factory_reset"} & theirs, theirs

    def sent(operation: str) -> list[dict[str, Any]]:
        return [body for _, done, body in far.sent if done == operation]

    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            DeviceAccess,
            "reboot",
            record,
            key=f"{key}:restart",
            values={"why": "No internet since this morning"},
        )
    assert not sent("device.reboot"), "sent before the job ran"
    with (
        cast.acting(*OPERATOR) as ctx,
        pytest.raises(ActionRefused, match=r"refused\.cannot_act"),
    ):
        carry_out(
            ctx,
            DeviceAccess,
            "reboot",
            record,
            key=f"{key}:restart-again",
            values={"why": "Once more"},
        )
    run(cast, far)
    assert [body["device"] for body in sent("device.reboot")] == [remote]

    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            DeviceAccess,
            "factory_reset",
            record,
            key=f"{key}:reset",
            values={"customer": "none", "why": "Wrong settings"},
        )
    run(cast, far)
    assert [body["device"] for body in sent("device.factory_reset")] == [remote]

    def rename(name: str) -> None:
        with cast.acting(*DESK) as ctx:
            carry_out(
                ctx,
                DeviceAccess,
                "wifi_name",
                record,
                key=f"{key}:{name}",
                values={"name": name},
            )

    # until the company has named the value that holds the name, it is refused
    with pytest.raises(ActionRefused, match=r"refused\.cannot_act"):
        rename("made-up-too-early")
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            settings.NETWORK_DOMAIN,
            settings.WIFI_NAME_PARAMETERS.key,
            NAME_PATH,
            tenant_id=ctx.tenant_id,
        )
    rename(NEW_NAME)
    run(cast, far)
    assert NEW_NAME in far.handed, "the new name never left for the device"
