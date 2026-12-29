"""A rule put away does nothing more and can't be switched on; a failed run is
tried again once, and only when the rule still does the same."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_workflow_runtime import automation_again, automations


def _rule(**said: object) -> SimpleNamespace:
    given = {
        "id": uuid.uuid4(),
        "set_code": "",
        "enabled": True,
        "archived_at": None,
        "archived_by": None,
        "published_version": 1,
    }
    return SimpleNamespace(**{**given, **said})


def test_putting_away_ends_what_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = _rule()
    run = SimpleNamespace(status="waiting", outcome="", finished_at=None)
    person = uuid.uuid4()
    db = SimpleNamespace(scalars=lambda query: [run], flush=lambda: None)
    monkeypatch.setattr(automations, "holds", lambda *a: True)
    monkeypatch.setattr(automations, "rule_of", lambda *a, **k: rule)
    automations.archive(db, uuid.uuid4(), person, rule.id)
    assert rule.enabled is False
    assert rule.archived_by == person
    assert (run.status, run.outcome) == ("skipped", "The rule was put away.")


@pytest.mark.parametrize("act", [automations.archive, automations.bring_back])
def test_without_the_right_nothing_is_put_away_or_brought_back(
    monkeypatch: pytest.MonkeyPatch, act
) -> None:  # noqa: ANN001
    monkeypatch.setattr(automations, "holds", lambda *a: False)
    with pytest.raises(automations.RuleError):
        act(SimpleNamespace(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4())


def test_a_put_away_rule_is_not_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = _rule(enabled=False, archived_at=datetime(2030, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(automations, "rule_of", lambda *a, **k: rule)
    with pytest.raises(automations.RuleError, match="put away"):
        automations.switch(
            SimpleNamespace(), uuid.uuid4(), uuid.uuid4(), rule.id, on=True
        )
    assert rule.enabled is False


def test_a_step_of_a_set_is_not_put_away(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = _rule(set_code="a.set")
    monkeypatch.setattr(automations, "holds", lambda *a: True)
    monkeypatch.setattr(automations, "rule_of", lambda *a, **k: rule)
    with pytest.raises(automations.RuleError):
        automations.archive(SimpleNamespace(), uuid.uuid4(), uuid.uuid4(), rule.id)


_FINE = {
    "status": "failed",
    "second_try": False,
    "put_away": False,
    "on": True,
    "stopped": False,
    "same_version": True,
}


def test_a_failed_run_of_a_rule_in_force_may_be_tried_again() -> None:
    assert automation_again.refusal_of(**_FINE) == ""


@pytest.mark.parametrize(
    "said",
    [
        {"status": "done"},
        {"status": "waiting"},
        {"status": "skipped"},
        {"second_try": True},
        {"put_away": True},
        {"on": False},
        {"stopped": True},
        {"same_version": False},
    ],
)
def test_no_second_try_otherwise(said: dict[str, object]) -> None:
    assert automation_again.refusal_of(**{**_FINE, **said})


def test_one_run_has_one_key_for_its_second_try() -> None:
    run = uuid.uuid4()
    assert automation_again.mark_of(run) == automation_again.mark_of(run)
    assert len(automation_again.mark_of(run)) <= 80
