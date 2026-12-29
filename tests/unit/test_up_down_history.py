"""A customer device's up and down is kept like a watched one's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_observability import collector


def _db(*watched: str) -> SimpleNamespace:
    """Nothing kept yet; ``watched`` are the devices watched for themselves."""
    return SimpleNamespace(
        execute=lambda query: [], scalars=lambda query: list(watched)
    )


def test_reported_states_are_kept_with_their_own_gap(monkeypatch) -> None:
    at = datetime(2030, 1, 1, tzinfo=UTC)
    said: list[tuple[str, str, timedelta]] = []
    reader = SimpleNamespace(states=lambda db, tenant: [("made-up", False, at)])
    entries = [SimpleNamespace(target=reader), SimpleNamespace(target=object())]
    monkeypatch.setattr(collector, "active_contributions", lambda point: entries)
    monkeypatch.setattr(collector, "_setting", lambda db, tenant, spec: 60)
    monkeypatch.setattr(
        collector,
        "measured",
        lambda db, **kept: said.append((kept["subject"], kept["said"], kept["gap"])),
    )
    assert collector.keep_states(_db(), tenant_id=uuid4()) == 1
    assert said == [("made-up", "down", timedelta(minutes=60))]
    # watched for itself: its own readings are its history
    assert collector.keep_states(_db("made-up"), tenant_id=uuid4()) == 0
