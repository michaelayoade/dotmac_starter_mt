"""Chasing after a restore (D-1666, D-1795). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_collections import chasing
from dotmac_kernel.app_keys import LastRestore

PAUSED_AT = datetime(2026, 3, 10, 6, tzinfo=UTC)
CONFIRMED = datetime(2026, 3, 10, 8, tzinfo=UTC)
RESTORE = LastRestore("mark", PAUSED_AT - timedelta(hours=20), PAUSED_AT, CONFIRMED)


@pytest.fixture(autouse=True)
def _day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chasing, "resolve", lambda *a, **k: 24)
    monkeypatch.setattr(chasing, "company_day", lambda db, t, at: at.date())


@pytest.mark.parametrize(
    ("restore", "hours_after", "waits"),
    [
        (None, 1, False),
        (RESTORE, 2, True),
        (RESTORE, 23, True),
        (RESTORE, 24, False),
        # still paused: a reminder by hand waits too
        (LastRestore("mark", None, PAUSED_AT, None), 1, True),
    ],
)
def test_nothing_is_missed_for_the_settings_hours(restore, hours_after, waits) -> None:
    now = CONFIRMED + timedelta(hours=hours_after)
    assert chasing.reading_back(None, uuid4(), restore, now) is waits


@pytest.mark.parametrize(
    ("first", "told"),
    [(date(2026, 3, 9), True), (date(2026, 3, 10), True), (date(2026, 3, 11), False)],
)
def test_the_lost_days_count_as_told(first: date, told: bool) -> None:
    assert chasing._lost_hours_told(None, uuid4(), RESTORE, first) is told
    assert chasing._lost_hours_told(None, uuid4(), None, first) is False


@pytest.mark.parametrize(
    ("step", "made"),
    [(chasing.ReachedStep.OVERDUE, 0), (chasing.ReachedStep.WARNING, 1)],
)
def test_the_lost_day_gets_no_second_reminder_and_the_warning_goes_again(
    step, made, monkeypatch: pytest.MonkeyPatch
) -> None:
    debt = SimpleNamespace(
        due_at=PAUSED_AT - timedelta(days=3),
        number="INV-1",
        customer_id=None,
        account_id=uuid4(),
    )
    monkeypatch.setattr(chasing, "_told_since", lambda *a: False)
    monkeypatch.setattr(chasing, "_take_turn", lambda *a: object())
    monkeypatch.setattr(chasing, "_tell_or_free", lambda *a: 1)
    monkeypatch.setattr(chasing, "_note_told", lambda *a: None)
    lines = [chasing.Line(debt, step)]
    sent = chasing.tell_customer(None, uuid4(), lines, CONFIRMED, restore=RESTORE)
    assert sent == made
