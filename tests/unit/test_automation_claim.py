"""A try is counted while all rules are stopped too, so a run whose save breaks
each time comes to an end."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_workflow_runtime import automations


def test_a_try_is_counted_while_all_are_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = SimpleNamespace(id=uuid.uuid4(), attempts=0, try_at=None)
    found = SimpleNamespace(first=lambda: (run, None))
    db = SimpleNamespace(execute=lambda query: found, flush=lambda: None)
    monkeypatch.setattr(automations, "stopped", lambda *a: True)
    monkeypatch.setattr(automations, "resolve", lambda *a, **k: 3)
    now = datetime(2026, 3, 2, tzinfo=UTC)
    assert automations._claim(db, uuid.uuid4(), now) == run.id
    assert run.attempts == 1
