"""A finished visit's word about the old device reaches the device, also where
the visit used no serial number. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_pon_access import visits


def test_a_finished_visit_puts_its_answer_on_the_old_device(monkeypatch) -> None:
    old = SimpleNamespace(serial_number="OLD1", due_back_since=None)
    service_ref = str(uuid4())
    partner = SimpleNamespace(
        serials=lambda db, tenant, visit: None,  # nothing fitted
        old_one=lambda db, tenant, visit: ("lost", service_ref),
    )
    said: list[tuple] = []
    monkeypatch.setattr(visits, "_visits", lambda: [partner])
    monkeypatch.setattr(
        visits.service,
        "old_device_said",
        lambda db, row, what, ref, now: said.append((row, what, ref)),
    )
    db = SimpleNamespace(scalars=lambda query: [old])
    visits.visit_done(
        SimpleNamespace(tenant_id=uuid4(), payload={"visit_id": str(uuid4())}), db
    )
    assert said == [(old, "lost", service_ref)]
