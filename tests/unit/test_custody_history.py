"""Each move of a device's custody leaves one line, and nothing else does.
Made-up devices. Not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_network_control import desired
from dotmac_network_control.models import DeviceCustodyEvent
from sqlalchemy import select

from tests.unit.test_device_changes import NOW, db, held, nobody_holds_back

__all__ = ["db", "held", "nobody_holds_back"]


def _lines(db):
    rows = db.scalars(select(DeviceCustodyEvent).order_by(DeviceCustodyEvent.at))
    return [(row.was, row.became, row.whose) for row in rows]


def test_taken_off_and_received_back_stand_in_the_history(db, held):
    tenant = uuid4()

    def release():
        desired.release(
            db,
            None,
            tenant_id=tenant,
            device_ref="MADE0001",
            holder="service-1",
            now=NOW,
        )

    release()
    release()  # said again: it moves nowhere
    assert _lines(db) == [("ok", "off_service", "service-1")]
    desired.receive(db, tenant_id=tenant, device_ref="MADE0001", now=NOW)
    assert sorted(_lines(db)) == [
        ("off_service", "clearing", "service-1"),
        ("ok", "off_service", "service-1"),
    ]
