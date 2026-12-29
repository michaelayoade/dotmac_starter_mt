"""Goals: the arithmetic of a score, and what the definitions promise."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_performance import goals, lists
from dotmac_performance.manifest import module


def _score(value, target, **how) -> Decimal:
    said = {k: None if v is None else Decimal(v) for k, v in how.items() if k != "down"}
    return goals.percent_of_target(
        Decimal(value), Decimal(target), lower_is_better=how.get("down", False), **said
    )


@pytest.mark.parametrize(
    ("value", "target", "how", "expected"),
    [
        (50, 100, {}, "50.00"),
        (100, 100, {}, "100.00"),
        (140, 100, {}, "100.00"),
        (140, 100, {"best": 150}, "140.00"),
        (170, 100, {"best": 150}, "150.00"),
        # a best at or short of the target: the target still counts whole
        (140, 100, {"best": 100}, "100.00"),
        (140, 100, {"best": 80}, "100.00"),
        (90, 100, {"best": 80}, "90.00"),
        (1, 4, {"down": True, "best": 6}, "100.00"),
        (60, 100, {"lowest": 50}, "20.00"),
        (40, 100, {"lowest": 50}, "0.00"),
        # lower is better: twice the target is worth nothing
        (6, 4, {"down": True}, "50.00"),
        (4, 4, {"down": True}, "100.00"),
        (9, 4, {"down": True}, "0.00"),
        # nothing to be made: reached or not
        (0, 0, {}, "100"),
        (1, 0, {"down": True}, "0"),
    ],
)
def test_score_of_a_value(value, target, how, expected):
    assert _score(value, target, **how) == Decimal(expected)


def _saved(held, **values):
    ctx = SimpleNamespace(db=SimpleNamespace(get=lambda model, key: held))
    typed = {
        name: value if isinstance(value, bool | str) else Decimal(value)
        for name, value in values.items()
    }
    goals.check_goal(ctx, uuid4(), typed)


@pytest.mark.parametrize(
    "said",
    [
        {"target": 100, "best": 80},
        {"target": 4, "best": 6, "lower_is_better": True},
        # from 10 down to 4: the lowest value says which side is better
        {"target": 4, "best": 6, "lowest": 10},
    ],
)
def test_a_best_short_of_the_target_is_refused_when_saved(said):
    with pytest.raises(BadRequestError, match="lies before the target"):
        _saved(None, **said)


def test_a_best_at_or_beyond_the_target_is_saved():
    _saved(None, target=100)
    _saved(None, target=100, best=100)
    _saved(None, target=100, best=150)
    _saved(None, target=4, best=2, lower_is_better=True)


def test_a_change_is_read_with_what_the_goal_holds():
    held = goals.Goal(target=Decimal(100), best=Decimal(80), lower_is_better=False)
    _saved(held, notes="kept from before")
    with pytest.raises(BadRequestError, match="lies before the target"):
        _saved(held, target=90)
    _saved(held, target=80)


def test_needs_people_and_party():
    assert module.dependencies == ("people", "party")


def test_a_measured_value_is_only_added_to():
    assert goals.GoalMeasure.__kind__.lifecycle.actions == ()


def test_the_middle_status_is_nobodys_to_press():
    held = {spec.code: spec.default_roles for spec in module.permissions}
    assert held[goals.FOLLOW] == (goals.FOLLOW,)
    steps = {a.code: a for a in goals.Goal.__kind__.lifecycle.actions}
    for code in ("achieve", "keep_on_track", "flag_at_risk"):
        assert steps[code].right == goals.FOLLOW
        assert steps[code].follows == ("measured",)


def test_a_template_is_used_only_by_its_step():
    codes = {a.code for a in lists.AppraisalTemplate.__kind__.lifecycle.actions}
    assert codes == set(lists.TEMPLATE_STEPS) | {"change_again"}


def test_a_person_proposes_and_is_shown_that_it_was_theirs():
    (own,) = goals.Goal.__kind__.shown
    assert own.creates and "proposed_by_self" in own.fields
    assert not own.changes and not own.actions


def test_a_goal_is_moved_only_by_who_may_see_its_figure(monkeypatch):
    goal = SimpleNamespace(measure_code="hr.days")
    locked = SimpleNamespace(tenant_id=uuid4(), actor_id=str(uuid4()))
    days = SimpleNamespace(
        values={"new_from": date(2027, 1, 1), "new_until": date(2027, 1, 31)}
    )
    monkeypatch.setattr(goals, "object_session", lambda row: None)
    monkeypatch.setattr(goals, "person_may_follow", lambda *a: False)
    with pytest.raises(ConflictError, match="may not see"):
        goals._move(locked, goal, days, datetime(2027, 1, 1, tzinfo=UTC))
