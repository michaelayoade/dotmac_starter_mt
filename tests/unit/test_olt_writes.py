"""Writing to an OLT: nothing without a proven recording, nothing twice."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_network_control.models import ChangeStatus, DeviceAccess, DeviceChange

from tests.unit import test_device_handover as handover

pytest.importorskip("dotmac_connector_olt_cli")

from dotmac_connector_olt_cli import writes  # noqa: E402
from dotmac_network_control import olt_writes  # noqa: E402

NOW, db = handover.NOW, handover.db
WANTED = writes.Wanted("0/1/2", 5, "SERIAL0001", 10, 20, 100, 100, 7)


class Device:
    """A made-up OLT that answers as told."""

    def __init__(self, *, at=None, held=None, ports=(), lose=False, others=False):
        self.at, self.held, self.ports = at, held, ports
        self.lose, self.others, self.wrote = lose, others, []

    def find_serial(self, session, serial):
        return self.at

    def serial_at(self, session, port, ont_id):
        return self.held

    def service_ports(self, session, port, ont_id):
        return self.ports

    def add_ont(self, session, wanted):
        self.wrote.append("ont")
        if self.lose:
            raise writes.Unread
        self.at, self.held = wanted.place, wanted.serial

    def add_service_port(self, session, wanted):
        self.wrote.append("port")
        self.ports = (wanted.service_port,)

    def unsaved_by_others(self, session):
        return self.others

    def save(self, session):
        self.wrote.append("save")
        return True


def test_no_model_has_a_recording():
    assert writes.WRITERS == {}


def test_a_device_that_says_nothing_of_itself_is_not_written(monkeypatch):
    monkeypatch.setattr(writes, "version", lambda session: None)
    assert not writes.same_version(None, None, "model", "firmware")


def test_registered_then_given_its_service_port():
    device = Device()
    assert writes.add(device, None, WANTED) == writes.DONE
    assert device.wrote == ["ont", "port"]
    assert writes.add(device, None, WANTED) == writes.DONE
    assert device.wrote == ["ont", "port"]


@pytest.mark.parametrize(
    ("device", "code"),
    [
        (Device(at=("0/1/3", 1)), "serial_elsewhere_0_1_3_1"),
        (Device(held="SERIAL0002"), "place_taken"),
        (
            Device(at=("0/1/2", 5), held="SERIAL0001", ports=((200, 100, 7),)),
            "other_service_port",
        ),
    ],
)
def test_what_is_already_there_is_left_alone(device, code):
    assert writes.add(device, None, WANTED) == writes.Said("refused", code)
    assert device.wrote == []


def test_a_lost_answer_is_not_sent_again():
    device = Device(lose=True)
    assert writes.add(device, None, WANTED) == writes.Said("unsure", "answer_lost")
    assert device.wrote == ["ont"]


@pytest.mark.parametrize("others", [True, None])
def test_somebody_elses_changes_are_never_saved(others):
    device = Device(others=others)
    assert writes.save(device, None).code == "others_unsaved"
    assert device.wrote == []


def test_refusals_are_worded():
    assert olt_writes.refusal("serial_elsewhere_0_1_3_4").endswith("at 0/1/3 4")
    assert olt_writes.refusal("no_recording") == olt_writes.NOT_PROVEN


@pytest.mark.parametrize(("minutes_ago", "saves"), [(6, 1), (4, 0)])
def test_eleven_wishes_and_a_limit_of_ten_are_still_saved(
    db, monkeypatch, minutes_ago, saves
):
    """The eleventh waits for the next hour; the ten written are saved once the
    last write is a few minutes old."""
    tenant, access_id = uuid4(), uuid4()
    wrote = NOW - timedelta(minutes=minutes_ago)
    access = DeviceAccess(
        id=access_id,
        tenant_id=tenant,
        device_ref="OLT-EXAMPLE",
        device_type="olt",
        connection="olt",
        unsaved_since=wrote,
    )
    changes = [
        DeviceChange(
            tenant_id=tenant,
            access_id=access_id,
            section_id=uuid4(),
            title="register",
            state=ChangeStatus.DONE if n < 10 else ChangeStatus.APPROVED,
            steps="{}",
            before_at=wrote,
            requested_by="person-1",
            sent_at=wrote if n < 10 else None,
        )
        for n in range(11)
    ]
    with _steps_by_action([], [DeviceChange.__table__]):  # born as they stood
        db.add_all([access, *changes])
        db.flush()
    monkeypatch.setattr(olt_writes, "resolve_value", lambda *a, **k: 5)
    monkeypatch.setattr(olt_writes.sending, "gate", lambda *a: "")

    class Carrier:
        def send(self, *args):
            return "operation-1"

    assert olt_writes._one(db, Carrier(), access, NOW) == saves
