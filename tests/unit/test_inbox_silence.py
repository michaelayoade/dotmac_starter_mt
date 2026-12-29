"""Silence: counted by the named company calendar; zero switches it off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox import silence


def test_the_hours_are_counted_by_the_calendar_the_setting_names(monkeypatch) -> None:
    asked: list[str] = []
    calendar = SimpleNamespace(hours_between=lambda since, until: 1.5)
    monkeypatch.setattr(silence, "resolve", lambda db, spec, tenant_id: "office")
    monkeypatch.setattr(
        silence,
        "calendar_for",
        lambda db, tenant, code: (asked.append(code), calendar)[1],
    )
    now = datetime(2031, 3, 3, 12, tzinfo=UTC)
    assert silence._waited(None, uuid4(), now - timedelta(days=3), now) == 1.5
    assert asked == ["office"]


def test_the_hours_are_a_setting_and_zero_switches_it_off() -> None:
    assert silence.HOURS.min_value == 0 and silence.HOURS.default == 4
