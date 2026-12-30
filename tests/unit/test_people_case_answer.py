"""The employee answers a case in their own words before it is decided."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import doctype
from dotmac_kernel.exceptions import ConflictError
from dotmac_people import planning
from dotmac_people.records import DisciplineCase


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planning, "company_day", lambda db, tenant, at: at.date())


def _case(**more: Any) -> Any:
    found = {
        "id": uuid4(),
        "tenant_id": uuid4(),
        "employee_id": uuid4(),
        "opened_at": datetime.now(UTC),
        "answered_at": None,
        "answer": None,
        "outcome": None,
    }
    return SimpleNamespace(**{**found, **more})


def _said(**values: str) -> Any:
    return SimpleNamespace(values=values)


@pytest.fixture
def days(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    held = [5]
    monkeypatch.setattr(planning, "resolve", lambda *a, **k: held[0])
    monkeypatch.setattr(planning, "_not_one_of", lambda *a, **k: None)
    return held


def _is(monkeypatch: pytest.MonkeyPatch, employee_id: Any) -> None:
    mine = None if employee_id is None else SimpleNamespace(id=employee_id)
    monkeypatch.setattr(planning.work, "staff_of", lambda *a, **k: mine)


def test_the_person_answers_their_own(
    monkeypatch: pytest.MonkeyPatch, days: list[int]
) -> None:
    case = _case()
    _is(monkeypatch, case.employee_id)
    planning._answer(None, case, _said(reply=" I was on leave. "), uuid4())
    assert case.answer == "I was on leave." and case.answered_at is not None


@pytest.mark.parametrize("who", [None, uuid4()])
def test_nobody_answers_for_somebody_else(
    monkeypatch: pytest.MonkeyPatch, days: list[int], who: Any
) -> None:
    """Planted: a manager, or an administrator, writing the answer."""
    case = _case()
    _is(monkeypatch, who)
    with pytest.raises(ConflictError):
        planning._answer(None, case, _said(reply="I agree."), uuid4())
    assert case.answer is None


def test_an_empty_answer_is_refused(
    monkeypatch: pytest.MonkeyPatch, days: list[int]
) -> None:
    case = _case()
    _is(monkeypatch, case.employee_id)
    with pytest.raises(ConflictError):
        planning._answer(None, case, _said(reply="  "), uuid4())


def test_a_decision_waits_for_the_answer_or_the_days(days: list[int]) -> None:
    with pytest.raises(ConflictError):
        planning._decide_case(None, _case(), _said(decision="Warned"), uuid4())
    answered = _case(answered_at=datetime.now(UTC))
    late = _case(opened_at=datetime.now(UTC) - timedelta(days=6))
    # a case opened before the answer existed does not wait
    older = _case(opened_at=None)
    for case in (answered, late, older):
        planning._decide_case(None, case, _said(decision="Warned"), uuid4())
        assert case.outcome == "Warned"
    days[0] = 0
    planning._decide_case(None, _case(), _said(decision="Warned"), uuid4())


def test_the_person_sees_no_draft_and_may_only_answer() -> None:
    (said,) = DisciplineCase.__kind__.shown
    assert said.account == "employee_id" and said.actions == ("answer",)
    assert "draft" not in dict(said.only)["status"]
    assert doctype.OWN_ACTIONS["people.discipline_case"] == frozenset({"answer"})
