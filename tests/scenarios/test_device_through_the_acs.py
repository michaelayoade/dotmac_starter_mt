"""A customer's router behind the ACS: a wished value reaches it and is read
back, an exchanged router is reset and the new one set up, and a preset goes to
several. The connector and the carrier are the real ones; only the management
server's HTTP edge is stood in (acs_provider). Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inventory.models import Item, ReturnCondition, Serial
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import settings
from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceSection,
)
from dotmac_pon_access.service import SWAPPED_EVENT
from dotmac_services.events import device_swapped
from sqlalchemy import select

from tests.scenarios.acs_provider import (
    Acs,
    Unit,
    acs_connection,
    asked_again,
    carried,
    job_round,
)
from tests.scenarios.browser import browsers, said
from tests.scenarios.equipment import sending_row
from tests.scenarios.first_device import gives
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.relaying import relay
from tests.scenarios.service_of import make_service
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_customer_device import app_key  # noqa: F401
from tests.scenarios.test_equipment_out_and_back import _move, _setup

OPERATOR = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")
ADMIN = ("the administrator", "admin")
DESK = ("desk", "agent")
STORE = ("store", "stores")
NAME_PATH = "Device.Made.Up.WiFi.SSID"
CHANNEL = "Device.Made.Up.WiFi.Channel"
INTERVAL = "Device.Made.Up.InformInterval"
PROBE = "Device.Made.Up.Probe"
NEW_NAME = "made-up-home-net"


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


def _unit(far: Acs, held: Held, serial: str) -> tuple[str, Unit]:
    device = f"made-up-{serial.lower()}"
    values = {NAME_PATH: "old-net", CHANNEL: "1", INTERVAL: "300", PROBE: "here"}
    return device, far.add(device, serial, values)


def _set(cast: Cast, *values: tuple[object, object]) -> None:
    """The network settings, as the administrator saves them."""
    with cast.acting(*ADMIN) as ctx:
        for spec, value in values:
            upsert_by_key(
                ctx.db,
                settings.NETWORK_DOMAIN,
                spec.key,  # type: ignore[attr-defined]
                value,
                tenant_id=ctx.tenant_id,
            )


def _sending(cast: Cast, held: Held, key: str, connection: str) -> None:
    with cast.acting(*MANAGER) as ctx:
        sending_row(ctx, held, f"{key}:sending", "sending", connection)
    with cast.acting(*MANAGER) as ctx:
        act(ctx, held, f"{key}:all", "sending", "sending", "send_all")


def _recorded(
    cast: Cast,
    held: Held,
    key: str,
    connection: str,
    serial: str,
    device: str,
    *,
    name: str = "device",
) -> UUID:
    """The router and how it is reached, each on its page. Gives the latter."""
    for held_as, code, given in (
        (
            name,
            "customer_device",
            {
                "device_kind": "router",
                "serial_number": serial,
                "vendor_family": "Made",
            },
        ),
        (
            f"access:{serial}",
            "device_access",
            {
                "device_ref": serial,
                "reached_as": "acs",
                "chosen": connection,
                "remote_ref": device,
            },
        ),
    ):
        with cast.acting(*OPERATOR) as ctx:
            make(ctx, held, f"{key}:{serial}:{code}", held_as, code, given=given)
    return UUID(held.ids[f"access:{serial}"])


def _changes(cast: Cast, *devices: UUID) -> dict[UUID, ChangeStatus]:
    with cast.acting(*OPERATOR) as ctx:
        return {
            row.id: row.state
            for row in ctx.db.scalars(
                select(DeviceChange).where(
                    DeviceChange.tenant_id == ctx.tenant_id,
                    DeviceChange.access_id.in_(devices),
                )
            )
        }


def _approve(cast: Cast, held: Held, key: str, *devices: UUID) -> None:
    """The network manager approves, on its page, each change that waits."""
    for change, state in _changes(cast, *devices).items():
        if state is ChangeStatus.APPROVAL:
            held.ids[f"change:{change}"] = str(change)
            with cast.acting(*MANAGER) as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:approve:{change}",
                    f"change:{change}",
                    "device_change",
                    "approve",
                )


def _wish_and_plan(cast: Cast, held: Held, key: str, device: UUID, value: str) -> None:
    """The operator wishes the name, has the device looked at and plans it."""
    wished = {"parameters": {NAME_PATH: {"value": value, "type": "xsd:string"}}}
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:wish",
            "section",
            "device_section",
            given={
                "access_id": str(device),
                "section": "configuration",
                "wanted": json.dumps(wished),
            },
        )
    job_round(cast)  # the device is looked at
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:plan",
            "change",
            "device_change",
            given={"section_id": held.ids["section"]},
        )


def _section(cast: Cast, held: Held) -> str:
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(DeviceSection, UUID(held.ids["section"]))
        return str(row.difference or "")


@pytest.mark.journey("J25")
@pytest.mark.usefixtures("app_key", "own_address")
def test_a_wished_value_waits_for_the_device_and_is_read_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serial = f"RTR{held.run[:8]}".upper()
    far = Acs()
    device, unit = _unit(far, held, serial)
    with acs_connection(cast, held, far) as connection:
        _sending(cast, held, key, connection)
        record = _recorded(cast, held, key, connection, serial, device)
        unit.online = False
        _wish_and_plan(cast, held, key, record, NEW_NAME)
        _approve(cast, held, key, record)
        job_round(cast)
        (change,) = _changes(cast, record)
        page = f"/admin/records/device_change/{change}"
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, "manager screen", "network_manager")
            assert _changes(cast, record)[change] is ChangeStatus.WAITING
            assert said(office.open(page), "Waiting")
            assert unit.holds(NAME_PATH) == "old-net"

            far.calls_in(device)
            asked_again(cast)
            assert unit.holds(NAME_PATH) == NEW_NAME
            assert _changes(cast, record)[change] is ChangeStatus.DONE
            assert said(office.open(page), "Done")
            assert _section(cast, held) == "", "right, and still said to differ"
    assert far.sent == [(device, "setParameterValues")], "sent more than once"


@pytest.mark.journey("J25", part=True)
@pytest.mark.usefixtures("app_key", "own_address")
def test_a_device_that_says_done_and_keeps_the_old_value(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serial = f"RTR{held.run[:8]}".upper()
    far = Acs()
    device, unit = _unit(far, held, serial)
    unit.keeps.add(NAME_PATH)
    with acs_connection(cast, held, far) as connection:
        _sending(cast, held, key, connection)
        record = _recorded(cast, held, key, connection, serial, device)
        _wish_and_plan(cast, held, key, record, NEW_NAME)
        _approve(cast, held, key, record)
        job_round(cast)
        (change,) = _changes(cast, record)
        assert _changes(cast, record)[change] is not ChangeStatus.DONE
        asked_again(cast)
        assert _changes(cast, record)[change] is ChangeStatus.UNKNOWN
        assert _section(cast, held) == NAME_PATH, "it is not said to differ"
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, "manager screen", "network_manager")
            page = office.open(f"/admin/records/device_change/{change}")
            assert said(page, "Unknown")
    assert unit.holds(NAME_PATH) == "old-net"
    assert far.sent == [(device, "setParameterValues")], "sent again by itself"


@pytest.mark.journey("J25", "J55")
@pytest.mark.usefixtures("app_key", "own_address")
def test_an_exchanged_router_is_reset_and_back_in_stock(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    old, new = f"OLD{held.run[:8]}".upper(), f"NEW{held.run[:8]}".upper()
    far = Acs()
    old_device, old_unit = _unit(far, held, old)
    new_device, new_unit = _unit(far, held, new)
    invoiced(cast, held, key, "prepaid", charged=False)
    service = make_service(cast, held, key)

    # both are the company's stock and go to the customer with the technician
    _setup(cast, held, key)
    _move(
        cast,
        held,
        f"{key}:receive",
        "receipt",
        {
            "movement": "receipt",
            "to_warehouse": held.ids["warehouse"],
            "from_warehouse": "",
        },
        {
            "quantity": "2",
            "unit_cost": "50.00",
            "serial": "",
            "serial_numbers": f"{old}\n{new}",
        },
    )
    with cast.acting(*STORE) as ctx:
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
        pieces = {
            row.serial_number: str(row.id)
            for row in ctx.db.scalars(
                select(Serial).where(Serial.tenant_id == ctx.tenant_id)
            )
        }
    for number in (old, new):
        _move(
            cast,
            held,
            f"{key}:issue:{number}",
            f"issue:{number}",
            {
                "movement": "transfer",
                "from_warehouse": held.ids["warehouse"],
                "to_warehouse": held.ids["van"],
            },
            {
                "quantity": "1",
                "unit_cost": "",
                "serial": pieces[number],
                "serial_numbers": "",
            },
        )
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"warehouse_id": held.ids["van"]},
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:planned", "visit", "visit", "plan", values=when)
    with cast.acting("technician", "field_technician") as ctx:
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        used = {
            "item_code": sku,
            "quantity": "2",
            "serial_numbers": f"{old}\n{new}",
        }
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    with cast.acting("planner", "planner") as ctx:
        act(ctx, held, f"{key}:approved", "visit", "visit", "approve")

    _set(
        cast,
        (settings.WIFI_NAME_PARAMETERS, NAME_PATH),
        (settings.RESET_PROBE, PROBE),
    )
    with acs_connection(cast, held, far) as connection:
        _sending(cast, held, key, connection)
        before = _recorded(cast, held, key, connection, old, old_device)
        gives(cast, held, key, service, old)
        with cast.acting(*DESK) as ctx:
            carry_out(
                ctx,
                DeviceAccess,
                "wifi_name",
                before,
                key=f"{key}:name",
                values={"name": NEW_NAME},
            )
        job_round(cast)
        _approve(cast, held, key, before)
        job_round(cast)
        assert old_unit.holds(NAME_PATH) == NEW_NAME

        after = _recorded(
            cast, held, key, connection, new, new_device, name="replacement"
        )
        with cast.acting(*OPERATOR) as ctx:
            act(
                ctx,
                held,
                f"{key}:swap",
                "device",
                "customer_device",
                "swap",
                values={"replacement": new, "why": "Broken"},
            )
        relay(cast, SWAPPED_EVENT, device_swapped)
        cast.run_job("services", "run_services")
        with cast.acting(*OPERATOR) as ctx:
            act(
                ctx,
                held,
                f"{key}:back",
                "device",
                "customer_device",
                "receive_back",
            )
        job_round(cast)  # the reset goes out
        _approve(cast, held, key, after)
        job_round(cast)  # the new one gets the customer's name
        asked_again(cast)  # the reset is confirmed
        assert old_unit.holds(NAME_PATH) == "old-net", "the old one was not reset"
        assert new_unit.holds(NAME_PATH) == NEW_NAME, "the new one is not set up"
        with cast.acting(*OPERATOR) as ctx:
            assert ctx.db.get(DeviceAccess, before).custody is Custody.OK
        assert ChangeStatus.DONE in _changes(cast, after).values()
    assert (old_device, "factoryReset") in far.sent
    assert (new_device, "factoryReset") not in far.sent

    # the same serial goes back onto the shelf
    with cast.acting(*STORE) as ctx:
        good = ctx.db.scalars(
            select(ReturnCondition.id).where(
                ReturnCondition.tenant_id == ctx.tenant_id,
                ReturnCondition.code == "good",
            )
        ).one()
    held.ids[old] = pieces[old]
    with cast.acting(*STORE) as ctx:
        act(
            ctx,
            held,
            f"{key}:stock",
            old,
            "serial_number",
            "take_back",
            values={"found": str(good), "into": held.ids["warehouse"]},
        )
    with cast.acting(*STORE) as ctx:
        row = ctx.db.get(Serial, UUID(pieces[old]))
        assert str(row.status) == "available", row.status


@pytest.mark.journey("J28")
@pytest.mark.usefixtures("app_key", "own_address")
def test_a_preset_goes_to_one_device_first_and_stops_at_a_failure(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serials = [f"PR{n}{held.run[:8]}".upper() for n in (1, 2)]
    far = Acs()
    units = [_unit(far, held, serial) for serial in serials]
    _set(cast, (settings.DEVICE_PRESETS, True))
    with acs_connection(cast, held, far) as connection:
        _sending(cast, held, key, connection)
        records = [
            _recorded(
                cast, held, key, connection, serial, device, name=f"device:{serial}"
            )
            for serial, (device, _) in zip(serials, units, strict=True)
        ]

        def apply(name: str, path: str, value: str) -> None:
            values = {"parameters": {path: {"value": value, "type": "xsd:string"}}}
            with cast.acting(*ADMIN) as ctx:
                make(
                    ctx,
                    held,
                    f"{key}:{name}",
                    name,
                    "device_preset",
                    given={
                        "name": f"Walk {name} {held.run[:8]}",
                        "chosen": connection,
                        "parameters": json.dumps(values),
                        "match_path": "",
                        "match_value": "",
                    },
                )
            for who, step in ((ADMIN, "find"), (MANAGER, "apply")):
                with cast.acting(*who) as ctx:
                    act(ctx, held, f"{key}:{name}:{step}", name, "device_preset", step)
            # the devices are looked at and the group change is made
            cast.run_job("network_control", "device_run")
            _approve(cast, held, f"{key}:{name}", *records)
            cast.run_job("network_control", "device_run")
            carried(cast)

        apply("interval", INTERVAL, "600")
        assert len(far.sent) == 1, "not one device alone first"
        job_round(cast)
        job_round(cast)
        assert [unit.holds(INTERVAL) for _, unit in units] == ["600", "600"]
        assert set(_changes(cast, *records).values()) == {ChangeStatus.DONE}

        for _, unit in units:
            unit.refuses.add(CHANNEL)
        earlier = set(_changes(cast, *records))
        apply("channel", CHANNEL, "6")
        job_round(cast)
        job_round(cast)
        ended = sorted(
            state.value
            for change, state in _changes(cast, *records).items()
            if change not in earlier
        )
        assert ended == ["cancelled", "refused"], ended
    assert len(far.sent) == 3, "the second device was tried after the failure"
    assert [unit.holds(CHANNEL) for _, unit in units] == ["1", "1"]
