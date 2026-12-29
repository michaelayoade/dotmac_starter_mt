"""Telling who asked when their place is served (not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import served, served_stop
from dotmac_sales.settings import TELL_KEPT_MONTHS


def test_an_ask_is_kept_a_year() -> None:
    assert TELL_KEPT_MONTHS.default == 12


def test_nothing_is_sent_that_cannot_be_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(served_stop, "link", lambda *a: None)
    monkeypatch.setattr(
        served,
        "send_served",
        stand_in(served.send_served, lambda *a, **k: pytest.fail("sent")),
    )
    lead = SimpleNamespace(
        tenant_id=uuid4(),
        id=uuid4(),
        party_id=uuid4(),
        tell_when_served_at=datetime.now(UTC),
    )
    assert served._send(None, lead, served.NOW_SERVED) is False


def test_stopping_deletes_the_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(served_stop, "write_audit_event", lambda *a, **k: None)
    lead = SimpleNamespace(
        tenant_id=uuid4(),
        id=uuid4(),
        tell_when_served_at=datetime.now(UTC),
        tell_when_served_words="Tell me",
        tell_when_served_told_at=None,
    )
    served_stop.forget(SimpleNamespace(flush=lambda: None), lead, "stopped")
    assert lead.tell_when_served_at is None and lead.tell_when_served_words is None
