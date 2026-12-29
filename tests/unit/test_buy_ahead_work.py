"""Money paid ahead still held after its day is listed. Written, not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import dotmac_subscriptions.work as work
import pytest
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2027, 3, 1, tzinfo=UTC)


@pytest.mark.parametrize(("ends_in", "listed"), [(-2, 1), (2, 0)])
def test_only_what_is_past_its_day_is_listed(monkeypatch, ends_in, listed) -> None:
    row = SimpleNamespace(line_key=uuid4())
    db = SimpleNamespace(execute=lambda said: [(object(), row)])
    last = SimpleNamespace(moved_days=0)
    monkeypatch.setattr(work, "_asked", stand_in(work._asked, lambda *a: [last]))
    monkeypatch.setattr(
        work,
        "line_state",
        stand_in(
            work.line_state,
            lambda *a: SimpleNamespace(ends_at=NOW + timedelta(days=ends_in)),
        ),
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid4(), now=NOW)
    assert len(work._held_past_their_day(ctx)) == listed
