"""Who reads what was said with a visit's customer, and for how long (written,
not run)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox.screens import visit_writing
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_work_orders import writing


def test_it_ends_the_set_days_after_the_visit_was_done() -> None:
    done = SimpleNamespace(
        status="completed", completed_at=datetime(2026, 1, 5, 12, tzinfo=UTC)
    )
    assert writing._reads_until(done, 1, date(2026, 1, 6), UTC)
    assert not writing._reads_until(done, 1, date(2026, 1, 7), UTC)
    open_one = SimpleNamespace(status="scheduled", completed_at=None)
    assert writing._reads_until(open_one, 1, date(2027, 1, 1), UTC)
    cancelled = SimpleNamespace(status="canceled", completed_at=None)
    assert not writing._reads_until(cancelled, 1, date(2026, 1, 5), UTC)


def test_nobody_without_an_account_is_read(monkeypatch) -> None:
    monkeypatch.setattr(
        visit_writing, "_accounts", stand_in(visit_writing._accounts, lambda *a: [])
    )
    assert (
        visit_writing.read(
            SimpleNamespace(),
            uuid4(),
            uuid4(),
            None,
            uuid4(),
            "",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )
        == []
    )


def test_no_portal_reads_it(monkeypatch) -> None:
    monkeypatch.setattr(writing, "writing_road", lambda: object())
    viewer = SimpleNamespace(person_id=uuid4(), audience="installer")
    assert writing.messages(None, None, [uuid4()], viewer) == {}
