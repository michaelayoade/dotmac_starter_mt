"""A visit's serial numbers reach the customer device records, from either side."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from dotmac_pon_access import visits
from dotmac_work_orders import customer_devices


def _work_orders():
    [entry] = [c.entry for c in customer_devices.CONTRIBUTIONS]
    return entry.target


def test_the_serials_of_every_line_are_read() -> None:
    tenant = uuid.uuid4()
    visit = SimpleNamespace(tenant_id=tenant, public_id="WO-1")
    lines = [
        SimpleNamespace(serial_numbers="abc1, abc2\nabc1"),
        SimpleNamespace(serial_numbers=None),
    ]
    db = SimpleNamespace(get=lambda model, key: visit, scalars=lambda query: lines)

    assert _work_orders().serials(db, tenant, uuid.uuid4()) == (
        "WO-1",
        {"abc1", "abc2"},
    )


def test_a_part_of_a_longer_serial_is_another_device() -> None:
    longer, exact = uuid.uuid4(), uuid.uuid4()
    rows = [("abc12", longer, "WO-2"), ("x1,ABC1", exact, "WO-1")]
    db = SimpleNamespace(execute=lambda query: rows)

    assert _work_orders().visit_of(db, uuid.uuid4(), "abc1") == (exact, "WO-1")


def _written(monkeypatch, partner) -> list[dict]:
    written: list[dict] = []
    monkeypatch.setattr(visits, "_visits", lambda: [partner])
    monkeypatch.setattr(
        visits.service, "revise", lambda db, **said: written.append(said)
    )
    return written


def test_a_device_without_a_visit_gets_it(monkeypatch) -> None:
    tenant, device, visit = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    asked: list[str] = []

    def scalars(query):
        asked.append(str(query))
        return SimpleNamespace(all=lambda: [device])

    written = _written(
        monkeypatch, SimpleNamespace(serials=lambda *a: ("WO-1", {"abc1"}))
    )

    visits.visit_done(
        SimpleNamespace(tenant_id=tenant, payload={"visit_id": str(visit)}),
        SimpleNamespace(scalars=scalars),
    )

    assert [x["record_id"] for x in written] == [device]
    assert written[0]["changes"] == {"visit_id": visit, "visit_name": "WO-1"}
    assert "visit_id IS NULL" in asked[0]


def test_a_device_recorded_later_takes_its_visit_once(monkeypatch) -> None:
    device, visit = uuid.uuid4(), uuid.uuid4()
    written = _written(
        monkeypatch, SimpleNamespace(visit_of=lambda *a: (visit, "WO-1"))
    )
    answers = iter(["abc1", None])  # the second time the visit is already named
    db = SimpleNamespace(scalar=lambda query: next(answers))

    visits.device_recorded(db, uuid.uuid4(), device)
    visits.device_recorded(db, uuid.uuid4(), device)

    assert [x["changes"]["visit_id"] for x in written] == [visit]
