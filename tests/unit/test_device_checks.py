"""Checks of a customer device: off at start, few an hour, and a ping only past
the send gate. Made-up recorded answers."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_network_control import checks, settings
from dotmac_network_control.models import DeviceRestart
from sqlalchemy import select

from tests.unit import test_device_handover as handover

NOW, customer_device = handover.NOW, handover.customer_device
db, held, nobody_holds_back = handover.db, handover.held, handover.nobody_holds_back

ROOT = "Device.Hosts."


@pytest.fixture
def said(monkeypatch, held):
    values = {spec.key: spec.default for spec in settings.SPECS}
    monkeypatch.setattr(checks, "_setting", lambda db, t, spec: values[spec.key])
    return values


def _ask(db, tenant, access, what="connected", target="", why="a fault call"):
    checks.ask(
        db,
        tenant_id=tenant,
        access_id=access,
        what=what,
        target=target,
        actor_ref="p",
        now=NOW,
        why=why,
    )


def test_nothing_is_asked_until_checks_are_on(db, said):
    tenant = uuid4()
    access, _ = customer_device(db, tenant)
    with pytest.raises(checks.CheckError, match="off"):
        _ask(db, tenant, access)


def test_a_target_is_an_address_or_a_name_and_there_are_few_an_hour(db, said):
    tenant = uuid4()
    access, _ = customer_device(db, tenant)
    said["device_checks"], said["device_checks_per_hour"] = True, 1
    with pytest.raises(checks.CheckError, match="address"):
        _ask(db, tenant, access, "ping", "192.0.2.1; reboot")
    _ask(db, tenant, access)
    row = db.scalar(select(DeviceRestart).where(DeviceRestart.tenant_id == tenant))
    row.state = "done"
    with pytest.raises(checks.CheckError, match="hour"):
        _ask(db, tenant, access)


def test_connected_devices_are_read_from_what_the_device_answers():
    answers = {
        f"{ROOT}HostNumberOfEntries": 1,
        f"{ROOT}Host.1.HostName": "example-phone",
        f"{ROOT}Host.1.IPAddress": "192.0.2.10",
    }

    def read(paths, *, refresh):
        return {path: answers[path] for path in paths if path in answers}

    assert checks._connected(read) == "1 connected\nexample-phone  192.0.2.10"


@pytest.mark.parametrize(
    "target",
    [
        "10.0.0.1",
        "100.64.0.1",
        "169.254.1.1",
        "127.0.0.1",
        "127.1",
        "224.0.0.1",
        "::1",
        "fd00::1",
        "::ffff:10.0.0.1",
        "64:ff9b::a00:1",
        "intranet.example",
    ],
)
def test_nothing_inside_is_pinged_or_traced(db, said, target):
    assert not checks.allowed_target(db, uuid4(), target)


def test_a_look_into_a_home_says_why(db, said):
    tenant = uuid4()
    access, _ = customer_device(db, tenant)
    said["device_checks"] = True
    with pytest.raises(checks.CheckError, match="why"):
        _ask(db, tenant, access, why=" ")


def test_a_public_address_or_a_listed_name_may_be(db, said):
    tenant = uuid4()
    # our own ranges not filled in: nothing but what is listed
    assert not checks.allowed_target(db, tenant, "1.1.1.1")
    said["device_check_own_ranges"] = "192.0.2.0/24"
    assert checks.allowed_target(db, tenant, "1.1.1.1")
    assert not checks.allowed_target(db, tenant, "fec0::1")
    said["device_check_targets"] = "portal.example, 10.0.0.1"
    assert checks.allowed_target(db, tenant, "portal.example")
    # listed or not, a private address is refused
    assert not checks.allowed_target(db, tenant, "10.0.0.1")
    said["device_check_own_ranges"] = "1.1.1.0/24"
    assert not checks.allowed_target(db, tenant, "1.1.1.1")
