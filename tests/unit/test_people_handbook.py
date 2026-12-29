"""Who has not read the handbook, and their reminder."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import handbook


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handbook, "company_day", lambda db, tenant, at: at.date())


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    monkeypatch.setattr(
        handbook,
        "raise_notice",
        stand_in(handbook.raise_notice, lambda *a, **k: found.append(k)),
    )
    return found


def _person(name: str) -> Any:
    return SimpleNamespace(id=uuid4(), party_id=uuid4(), employee_name=name)


def _setup(
    monkeypatch: pytest.MonkeyPatch, every: int, people: list[Any], read: set[Any]
) -> None:
    doc = SimpleNamespace(id=uuid4(), title="Handbook", edition="2")
    monkeypatch.setattr(handbook, "resolve", lambda *a, **k: every)
    monkeypatch.setattr(handbook, "_published", lambda *a: [doc])
    monkeypatch.setattr(handbook, "_readers", lambda *a: read)
    monkeypatch.setattr(handbook, "_staff", lambda *a: people)


def test_only_those_who_have_not_read_are_reminded(
    monkeypatch: pytest.MonkeyPatch, told: list[dict[str, Any]]
) -> None:
    done, owing = _person("Done"), _person("Owing")
    _setup(monkeypatch, 7, [done, owing], {done.id})
    handbook.remind(None, uuid4(), datetime(2026, 3, 3, tzinfo=UTC))
    (one,) = told
    assert one["audiences"] == {"person": [owing.party_id]}
    assert one["values"] == {"name": "Owing", "what": "Handbook (2)"}


def test_one_key_a_period(
    monkeypatch: pytest.MonkeyPatch, told: list[dict[str, Any]]
) -> None:
    _setup(monkeypatch, 7, [_person("Owing")], set())
    first = date.fromordinal(date(2026, 3, 3).toordinal() // 7 * 7)
    start = datetime(first.year, first.month, first.day, tzinfo=UTC)
    for days in (0, 6, 7):
        handbook.remind(None, uuid4(), start + timedelta(days=days))
    keys = [one["key"] for one in told]
    assert keys[0] == keys[1] and keys[1] != keys[2]


def test_nought_reminds_nobody(
    monkeypatch: pytest.MonkeyPatch, told: list[dict[str, Any]]
) -> None:
    _setup(monkeypatch, 0, [_person("Owing")], set())
    handbook.remind(None, uuid4(), datetime(2026, 3, 3, tzinfo=UTC))
    assert told == []
