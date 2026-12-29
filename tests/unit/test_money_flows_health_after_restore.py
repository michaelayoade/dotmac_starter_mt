"""App health names a charge held after a restore (D-1919). Written new, not run.

Stand-ins: no database; the rows are given by the case, and pricing a held
charge would fail the case."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_money_flows import health

SINCE = datetime(2026, 3, 12, tzinfo=UTC)


def _ask(monkeypatch, rows) -> tuple[dict, list]:
    def never(*a):
        raise AssertionError("a held charge was priced")

    monkeypatch.setattr(health, "_refused_now", never)
    db = SimpleNamespace(scalars=lambda query: [], execute=lambda query: iter(rows))
    return health.unpriced_waiting(db, uuid4())


def test_a_held_charge_is_one_line_with_its_reason(monkeypatch) -> None:
    row = ("app", "service", "a", 1, "It may have been billed.", SINCE, "mark")
    assert _ask(monkeypatch, [row]) == (
        {"It may have been billed.": [SINCE]},
        [],
    )


def test_answered_or_stopped_there_is_no_line(monkeypatch) -> None:
    # neither is a waiting row any more
    assert _ask(monkeypatch, []) == ({}, [])
