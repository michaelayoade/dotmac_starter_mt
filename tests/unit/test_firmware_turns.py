"""Firmware goes to one device first, and stops at a failure. Made-up rows."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from dotmac_network_control import firmware
from dotmac_network_control.models import DeviceRestart

from tests.unit import test_device_handover as handover

NOW, db = handover.NOW, handover.db


def _row(db, tenant, state, minutes=0):
    row = DeviceRestart(
        id=uuid4(),
        tenant_id=tenant,
        access_id=uuid4(),
        what=firmware.FIRMWARE,
        why="update",
        target="11111111-1111-1111-1111-111111111111",
        asked_by="person-1",
        asked_at=NOW + timedelta(minutes=minutes),
        state=state,
    )
    db.add(row)
    db.flush()
    return row


def test_one_goes_first_then_up_to_the_limit(db):
    tenant = uuid4()
    for _ in range(4):
        _row(db, tenant, "asked")
    assert len(firmware.turn(db, tenant, 3)) == 1
    _row(db, tenant, "done")
    assert len(firmware.turn(db, tenant, 3)) == 3


def test_a_failure_stops_what_waits(db):
    tenant = uuid4()
    waiting = _row(db, tenant, "asked")
    _row(db, tenant, "refused", minutes=1)
    assert firmware.turn(db, tenant, 3) == []
    assert waiting.state == "not_sent"
    again = _row(db, tenant, "asked", minutes=2)
    assert firmware.turn(db, tenant, 3) == [again.id]
