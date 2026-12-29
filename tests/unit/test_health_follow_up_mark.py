"""D-691: "Done by hand" on a company's health page writes the mark the figure
reads, whichever page runs it; a line nobody has is refused and writes nothing."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import app_health, record_follow_ups


def _mark(monkeypatch: pytest.MonkeyPatch, waiting: list[tuple]) -> list[dict]:
    written: list[dict] = []
    monkeypatch.setattr(record_follow_ups, "outstanding", lambda *a, **k: waiting)
    monkeypatch.setattr(
        record_follow_ups,
        "write_audit_event",
        lambda _db, **said: written.append(said),
    )
    context = SimpleNamespace(db=None, tenant_id=uuid4())
    app_health._followed(context, "ref-1", "person-1")
    return written


def test_the_mark_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    (said,) = _mark(monkeypatch, [("ref-1", "tell the customer", "record-1", None)])
    assert said["action"] == "kernel.health.marked"
    assert (said["entity_id"], said["actor_id"]) == ("ref-1", "person-1")


def test_a_line_nobody_has_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LookupError):
        _mark(monkeypatch, [])
