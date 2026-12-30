"""A customer changes their own Wi-Fi name and password, and their home network's
address, from their portal, once the router is recorded as theirs: the operator
records it, says it is reached behind the ACS and gives it to their service.

The ACS is a stand-in: nothing is sent to equipment. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import settings, tasks

from tests.scenarios.equipment import listed, run, sending_row
from tests.scenarios.first_device import gives
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import give_value, page_of
from tests.scenarios.service_of import make_service
from tests.scenarios.test_customer_device import _Acs, app_key  # noqa: F401

OPERATOR = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")
NAME = "made-up-home-net"
PASSWORD = "made-up-passphrase-1"
HOME = "192.168.1.1"


class Acs(_Acs):
    def served(self, db: Any, tenant_id: UUID) -> set[str]:
        return {"acs.device.find.v1"}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def acs() -> Iterator[Acs]:
    before = tasks.carrier()
    far = Acs()
    tasks.install_carrier(far)
    yield far
    tasks.install_carrier(before)  # type: ignore[arg-type]


@pytest.mark.journey("J26")
@pytest.mark.usefixtures("app_key")
def test_a_customer_changes_their_own_wifi(cast: Cast, acs: Acs) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serial = f"RTR{held.run[:8]}".upper()
    invoiced(cast, held, key, "prepaid", charged=False)
    service = make_service(cast, held, key)
    with cast.acting("the administrator", "admin") as ctx:
        for spec, value in (
            (settings.WIFI_NAME_PARAMETERS, "Device.Made.Up.WiFi.SSID"),
            (settings.WIFI_KEY_PARAMETERS, "Device.Made.Up.WiFi.Key"),
            (settings.CUSTOMER_WIFI, True),
            (settings.LAN_ADDRESS_PARAMETERS, "Device.Made.Up.LAN.Address"),
            (settings.LAN_MASK_PARAMETERS, "Device.Made.Up.LAN.Mask"),
            (settings.CUSTOMER_LAN_CHANGE, True),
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
                "remote_ref": f"made-up-{held.run[:8]}",
            },
        ),
    ):
        with listed("acs-1"), cast.acting(*OPERATOR) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)
    record = UUID(held.ids["access"])

    with cast.acting("desk", "agent") as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id

    # not theirs yet: there is no such page
    with pytest.raises(NotFoundError), cast.outside("customer", party) as ctx:
        page_of(ctx, "device_access", record)

    gives(cast, held, key, service, serial)

    def page() -> str:
        with cast.outside("customer", party) as ctx:
            return page_of(ctx, "device_access", record)

    offered = page()
    for field in ("wifi_name", "wifi_key"):
        assert f"/secret/device_access/{record}/{field}" in offered, field

    with cast.outside("customer", party) as ctx:
        wrong = give_value(
            ctx, "device_access", record, "wifi_key", PASSWORD, "something-else"
        )
        assert wrong.status_code != 303, "two different passwords were taken"
    for field, value in (("wifi_name", NAME), ("wifi_key", PASSWORD)):
        with cast.outside("customer", party) as ctx:
            saved = give_value(ctx, "device_access", record, field, value, value)
            assert saved.status_code == 303, bytes(saved.body).decode()
        run(cast, acs)

    assert NAME in acs.handed and PASSWORD in acs.handed, "never left for the router"
    after = page()
    assert "On your device since" in after, "the customer is not told it arrived"
    assert PASSWORD not in after, "the password is shown"

    # their home network: a public address is refused, a home one reaches the router
    def give(field: str, value: str) -> Any:
        with cast.outside("customer", party) as ctx:
            return give_value(ctx, "device_access", record, field, value, value)

    refused = give("lan_address", "203.0.113.1")
    assert refused.status_code != 303, "a public address was taken"
    assert "a home network uses addresses in" in bytes(refused.body).decode()
    saved = give("lan_address", HOME)
    assert saved.status_code == 303, bytes(saved.body).decode()
    run(cast, acs)
    assert HOME in acs.handed, "the address never left for the router"
    assert HOME in page(), "the customer is not shown the address they gave"
    # three changes a day, as the company's setting stands: this is the fourth
    over = give("lan_mask", "255.255.255.0")
    assert over.status_code != 303, "a fourth change in a day was taken"
    assert "all the changes allowed for today" in bytes(over.body).decode()
