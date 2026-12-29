"""A priority's own hours are a different row from the category's."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_ticketing import category_hours


def _row(priority: str | None, day: int) -> SimpleNamespace:
    return SimpleNamespace(priority=priority, from_day=date(2030, 1, day))


def test_each_priority_has_its_own_row_in_force(monkeypatch) -> None:
    rows = (_row("urgent", 5), _row(None, 4), _row("urgent", 2))
    monkeypatch.setattr(category_hours, "history", lambda *_, **__: rows)
    on = {"scope": None, "category_id": None, "day": date(2030, 1, 9)}
    assert category_hours.in_force(None, **on) is rows[1]
    assert category_hours.in_force(None, priority="urgent", **on) is rows[0]
    assert category_hours.priorities_set(None, **on) == (rows[0],)


@pytest.mark.parametrize(
    ("priority", "given", "stored"),
    [("low", 0, 0), ("low", None, None), (None, 0, None), (None, None, 8)],
)
def test_nought_and_empty_say_different_things_for_a_priority(
    monkeypatch, priority, given, stored
) -> None:
    held = SimpleNamespace(response_hours=8, resolution_hours=8)
    monkeypatch.setattr(category_hours, "in_force", lambda *_, **__: held)
    row = category_hours.record(
        SimpleNamespace(add=lambda _: None, flush=lambda: None),
        scope=SimpleNamespace(tenant_id=uuid4()),
        category_id=uuid4(),
        from_day=date(2030, 1, 1),
        response_hours=given,
        resolution_hours=8,
        set_by=None,
        now=datetime(2030, 1, 1, tzinfo=UTC),
        priority=priority,
    )
    assert row.response_hours == stored
