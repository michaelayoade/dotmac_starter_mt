"""Company events: the answer is the invited person's, and a reminder."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import doctype
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import events

_TODAY = date(2026, 3, 3)


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "company_day", lambda db, tenant, at: at.date())


def _invitation(**more: Any) -> Any:
    found = {
        "id": uuid4(),
        "tenant_id": uuid4(),
        "employee_id": uuid4(),
        "title": "Open day",
        "on_day": date(2026, 3, 4),
        "status": "invited",
        "called_off": False,
    }
    return SimpleNamespace(**{**found, **more})


def _is(monkeypatch: pytest.MonkeyPatch, employee_id: Any) -> None:
    mine = None if employee_id is None else SimpleNamespace(id=employee_id)
    monkeypatch.setattr(events.work, "staff_of", lambda *a, **k: mine)


def test_only_the_person_invited_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    one = _invitation()
    _is(monkeypatch, one.employee_id)
    assert events.answer_blocked(None, one, uuid4(), _TODAY) == ""
    _is(monkeypatch, uuid4())
    assert events.answer_blocked(None, one, uuid4(), _TODAY)


@pytest.mark.parametrize("more", [{"called_off": True}, {"on_day": date(2026, 3, 2)}])
def test_no_answer_to_what_is_over_or_off(
    monkeypatch: pytest.MonkeyPatch, more: dict[str, Any]
) -> None:
    one = _invitation(**more)
    _is(monkeypatch, one.employee_id)
    assert events.answer_blocked(None, one, uuid4(), _TODAY)


def test_the_reminder_goes_on_the_set_day(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[str] = []
    person = SimpleNamespace(party_id=uuid4(), employee_name="A")
    one = _invitation()
    monkeypatch.setattr(events, "resolve", lambda *a, **k: "1")
    monkeypatch.setattr(events, "_invitations", lambda *a: [(one, person)])
    monkeypatch.setattr(
        events,
        "raise_notice",
        stand_in(events.raise_notice, lambda *a, **k: told.append(k["key"])),
    )
    events.remind(None, uuid4(), datetime(2026, 3, 3, tzinfo=UTC))
    assert told == [f"people.event_reminder:{one.id}:2026-03-04:1"]


def test_the_person_may_only_say_yes_or_no() -> None:
    assert doctype.OWN_ACTIONS["people.event_invitation"] == frozenset(
        {"say_yes", "say_no"}
    )
