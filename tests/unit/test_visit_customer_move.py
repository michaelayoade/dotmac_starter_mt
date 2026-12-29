"""A customer moves a planned visit only while switched on and early enough, and
keeps the person chosen for it."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from dotmac_work_orders import booking


def test_it_is_too_late_within_the_notice(monkeypatch) -> None:
    now = datetime(2030, 1, 6, 12, tzinfo=UTC)
    monkeypatch.setattr(booking, "_said", lambda db, tenant, spec: 24)
    visit = SimpleNamespace(tenant_id=uuid4(), scheduled_start=now + timedelta(days=2))
    assert not booking.too_late_to_move(None, visit, now)
    visit.scheduled_start = now + timedelta(hours=23)
    assert booking.too_late_to_move(None, visit, now)


def test_a_move_keeps_the_same_person() -> None:
    person = uuid4()
    assert booking._kept(SimpleNamespace(status="scheduled", installer_id=person))
    assert not booking._kept(SimpleNamespace(status="offered", installer_id=person))
