"""A leaver leaves the leader's view the day after the last working day, and a
missed goal or a final scorecard reopens until something has used it."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_people.employed import left
from dotmac_performance import appraisals, goals, manifest, plans


def test_the_last_working_day_still_counts_as_here() -> None:
    clause = left(None, uuid4(), date(2027, 3, 31))
    said = str(clause.compile(compile_kwargs={"literal_binds": True}))
    assert "date_of_leaving < '2027-03-31'" in said
    assert "date_of_leaving <= " not in said


@pytest.mark.parametrize(
    "filtered",
    [
        # the leader named as reviewer of an appraisal, and the leader a plan names
        lambda viewer: manifest._my_appraisals(viewer),
        lambda viewer: manifest._led(plans.ImprovementPlan)(viewer),
    ],
    ids=["named reviewer", "named leader of a plan"],
)
def test_a_leaver_is_left_out_however_the_leader_is_named(filtered) -> None:
    clause = filtered(SimpleNamespace(person_id=uuid4()))
    assert "date_of_leaving <" in str(clause)


@pytest.mark.parametrize("counted", [True, False])
def test_a_goal_an_appraisal_counted_stays_missed(monkeypatch, counted: bool) -> None:
    monkeypatch.setattr(goals, "object_session", lambda row: object())
    monkeypatch.setattr(appraisals, "counted_goal", lambda *a: counted)
    goal = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    assert (goals._counted(None, goal) is not None) is counted


@pytest.mark.parametrize("later", [uuid4(), None])
def test_a_scorecard_a_later_one_used_stays_final(monkeypatch, later) -> None:
    db = SimpleNamespace(scalar=lambda statement: later)
    monkeypatch.setattr(plans.sa.orm, "object_session", lambda row: db)
    card = SimpleNamespace(
        tenant_id=uuid4(), employee_id=uuid4(), until_day=date(2027, 3, 31)
    )
    assert (plans._already_used(None, card) is not None) is (later is not None)
