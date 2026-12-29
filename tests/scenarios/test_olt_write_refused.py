"""What is true of an OLT today: a device wished on one of its places is read,
planned, approved and then refused before any change, and the pages say that no
recording proves the model. The real connector; only the OLT's shell is stood
in. Written new, not run.

Where the shell's answer is known from: the device library's own corpus
(ont_inventory/empty_explicit), which is HAND-AUTHORED after the vendor's
layout and is no recording of a real OLT. Nothing is assumed of a write: none
is ever sent.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_connector_olt_cli import OltCliPlugin
from dotmac_device_cli.testing import FakeClock, InMemoryLockBackend, ReplayChannel
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_integration.device_carrier import IntegratorCarrier
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import tasks
from dotmac_network_control.models import ChangeStatus, DeviceChange, DeviceSection
from sqlalchemy import select

from tests.scenarios.acs_provider import job_round
from tests.scenarios.browser import browsers, said
from tests.scenarios.equipment import sending_row
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.queued import queues_a_run
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_device_through_the_acs import (
    ADMIN,
    MANAGER,
    OPERATOR,
    own_address,  # noqa: F401
)

_NOTHING_WRITTEN = "nothing is written: no recording proves this model"
_EMPTY_PORT = (
    Path(__file__).resolve().parents[2]
    / "packages/dotmac-device-cli/tests/transcripts/huawei"
    / "ont_inventory/empty_explicit.txt"
)
_MODES = {
    "config\n": "lab-olt(config)#",
    "interface gpon 0/2\n": "lab-olt(config-if-gpon-0/2)#",
}


class _Shell(ReplayChannel):
    def __init__(self, clock: FakeClock, seen: list[str]) -> None:
        super().__init__(clock, modes=dict(_MODES))
        self.seen = seen

    def send(self, data: str) -> int:
        self.seen.append(data)
        if data.startswith("display ont info 0/2"):
            text = _EMPTY_PORT.read_text().replace("{command}", data.rstrip("\n"))
            self.replies = {data: text}
        return super().send(data)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J25", part=True)
@pytest.mark.usefixtures("app_key", "own_address")
def test_an_olt_is_read_and_not_written(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    clock, typed = FakeClock(), []

    def open_shell(**login: object) -> tuple[_Shell, object]:
        return _Shell(clock, typed), lambda: None

    registry = ConnectorRegistry(
        (OltCliPlugin(InMemoryLockBackend().store, opener=open_shell, clock=clock),)
    )
    name = f"Walk OLT {held.run[:8]}"
    before = tasks.carrier()
    connector_source.install_connector_source(lambda: registry)
    tasks.install_carrier(IntegratorCarrier())
    try:
        # one connection for a group of devices: saved with no address
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            made = office.send(
                office.open("/admin/connections/new?kind=olt_cli"),
                "/admin/connections/new",
                kind="olt_cli",
                name=name,
                c_username="reader",
                c_host_key="ssh-rsa AAAAexample",
                c_vendor="huawei",
                c_model="MA5800-X2",
                c_firmware="V100R019C00",
                c_limiter_key=f"walk-{held.run[:8]}",
                c_port="22",
                allowed_range="192.0.2.0/24",
                p_olt_password="made-up-password",
            )
            assert made.status_code == 303, "the connection was not added"
            address = made.headers["location"]
            with queues_a_run(cast, "integration:connection_test", "connection_test:%"):
                tried = office.send(
                    office.open(address), f"{address}/test", activate="on"
                )
                assert tried.status_code == 303, "the test was not asked for"
            assert f'{address}/pause"' in office.open(address).text

        with cast.acting(*MANAGER) as ctx:
            sending_row(ctx, held, f"{key}:sending", "sending", name)
        with cast.acting(*MANAGER) as ctx:
            act(ctx, held, f"{key}:all", "sending", "sending", "send_all")
        with cast.acting(*OPERATOR) as ctx:
            make(
                ctx,
                held,
                f"{key}:olt",
                "olt",
                "device_access",
                given={
                    "device_ref": f"OLT-{held.run[:8]}",
                    "reached_as": "olt",
                    "chosen": name,
                    "address": "192.0.2.20",
                },
            )
        olt = UUID(held.ids["olt"])
        with cast.acting(*MANAGER) as ctx:
            act(ctx, held, f"{key}:open", "olt", "device_access", "open_olt")
        with cast.acting(*ADMIN) as ctx:
            make(
                ctx,
                held,
                f"{key}:profile",
                "profile",
                "olt_profile",
                given={
                    "name": f"Walk profile {held.run[:8]}",
                    "line_profile": "10",
                    "service_profile": "10",
                    "vlan": "100",
                    "user_vlan": "100",
                    "traffic_profile": "6",
                },
            )
        with cast.acting(*OPERATOR) as ctx:
            act(
                ctx,
                held,
                f"{key}:wish",
                "olt",
                "device_access",
                "wish_from_profile",
                values={
                    "profile": held.ids["profile"],
                    "port": "0/2/1",
                    "number": "0",
                    "serial": "4857544300000001",
                },
            )
        cast.run_job("network_control", "device_run")  # the port is read
        with cast.acting(*OPERATOR) as ctx:
            section = ctx.db.scalars(
                select(DeviceSection).where(
                    DeviceSection.tenant_id == ctx.tenant_id,
                    DeviceSection.access_id == olt,
                )
            ).one()
            assert section.difference == "not_registered", section.look_failed
            held.ids["section"] = str(section.id)
        with cast.acting(*OPERATOR) as ctx:
            make(
                ctx,
                held,
                f"{key}:plan",
                "change",
                "device_change",
                given={"section_id": held.ids["section"]},
            )
        with cast.acting(*MANAGER) as ctx:
            act(ctx, held, f"{key}:approve", "change", "device_change", "approve")
        job_round(cast)
        with cast.acting(*OPERATOR) as ctx:
            change = ctx.db.get(DeviceChange, UUID(held.ids["change"]))
            assert change.state is ChangeStatus.REFUSED, change.state
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, "manager screen", "network_manager")
            page = office.open(f"/admin/records/device_access/{olt}")
            assert said(page, _NOTHING_WRITTEN), "the OLT's page does not say why"
    finally:
        tasks.install_carrier(before)  # type: ignore[arg-type]
        connector_source.install_connector_source(None)
    assert any(line.startswith("display ont info") for line in typed), "never read"
    assert not [line for line in typed if line.startswith(("ont add", "service-port"))]
