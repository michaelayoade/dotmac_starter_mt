"""Visits and leave beside the duties, each only for who may see all of them."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import coming
from dotmac_people import calendar_entries


def test_only_who_holds_the_right_sees_a_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = SimpleNamespace(
        label="Leave",
        right="people.leave.read",
        days=lambda *a: [(date(2030, 1, 2), "A")],
    )
    monkeypatch.setattr(
        coming, "active_contributions", lambda _: [SimpleNamespace(target=source)]
    )
    monkeypatch.setattr(coming, "resolve", lambda *a, **k: 14)
    seen = coming.coming(
        None,  # type: ignore[arg-type]
        uuid4(),
        today=date(2030, 1, 1),
        holds=lambda _: False,
    )
    assert seen == []
    assert coming.coming(
        None,  # type: ignore[arg-type]
        uuid4(),
        today=date(2030, 1, 1),
        holds=lambda _: True,
    ) == [(date(2030, 1, 2), "Leave", "A")]


@pytest.mark.parametrize("shared", [False, True])
def test_leave_nobody_reads_for_is_shown_only_where_colleagues_may(
    monkeypatch: pytest.MonkeyPatch, shared: bool
) -> None:
    asked: list[object] = []
    monkeypatch.setattr(calendar_entries, "resolve", lambda *a, **k: shared)
    db = SimpleNamespace(execute=lambda query: asked.append(query) or [])
    found = calendar_entries.CALENDAR_LEAVE.target.days(
        db, uuid4(), date(2030, 1, 1), date(2030, 1, 15)
    )
    # no reader known: nothing is even read while the setting is off
    assert found == [] and len(asked) == int(shared)
