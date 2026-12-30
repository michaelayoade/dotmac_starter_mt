"""A finished training's certificate becomes a skill on the staff record."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_people import workforce_leave as bridge


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "company_day", lambda db, tenant, at: at.date())
    monkeypatch.setattr(bridge, "company_zone", lambda db, tenant: UTC)


class _Db:
    def __init__(self, held: Any) -> None:
        self.held = held

    def scalar(self, *a: Any, **k: Any) -> Any:
        return self.held

    def flush(self) -> None:
        pass


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    found: list[Any] = []

    def certify(db: Any, *, scope: Any, command: Any) -> Any:
        found.append(SimpleNamespace(command=command, ended_on=None))
        return found[-1]

    monkeypatch.setattr(bridge, "certify_worker_skill", certify)
    return found


def _give(held: Any, issued: date, expires: date | None) -> None:
    bridge._give(_Db(held), uuid4(), "somebody", uuid4(), 1, issued, expires)


def test_a_new_skill_ends_when_the_certificate_does(made: list[Any]) -> None:
    _give(None, date(2026, 3, 1), date(2027, 3, 1))
    (one,) = made
    assert one.command.proficiency == 1 and one.ended_on == date(2027, 3, 1)


def _held(ended_on: date | None) -> Any:
    return SimpleNamespace(
        ended_on=ended_on, verified_at=datetime(2026, 3, 1, tzinfo=UTC)
    )


@pytest.mark.parametrize("ended_on", [None, date(2026, 4, 1)])
def test_the_same_certificate_changes_nothing(
    made: list[Any], ended_on: date | None
) -> None:
    """Planted: a skill a person ended is not given back by the next run."""
    held = _held(ended_on)
    _give(held, date(2026, 3, 1), None)
    assert held.ended_on == ended_on and made == []


def test_a_newer_certificate_carries_an_ended_skill_on(made: list[Any]) -> None:
    held = _held(date(2026, 4, 1))
    _give(held, date(2026, 5, 1), date(2027, 5, 1))
    assert held.ended_on == date(2027, 5, 1) and made == []


def test_switched_off_nothing_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "resolve", lambda *a, **k: False)
    bridge.skills_from_training(None, uuid4(), datetime(2026, 3, 1, tzinfo=UTC))
