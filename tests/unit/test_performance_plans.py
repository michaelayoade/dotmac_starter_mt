"""Improvement plans and scorecards: what the employee is shown."""

from __future__ import annotations

from dotmac_performance import plans


def test_an_employee_never_sees_a_draft_plan_or_the_health_mark():
    (own,) = plans.ImprovementPlan.__kind__.shown
    assert "draft" not in dict(own.only)["status"]
    assert "health_related" not in own.fields


def test_only_a_final_scorecard_is_the_employees_to_see():
    (own,) = plans.Scorecard.__kind__.shown
    assert dict(own.only) == {"status": ("final",)}


def test_a_plan_is_unsettled_until_it_ended():
    assert set(plans.UNSETTLED) == {"draft", "active", "review", "longer"}
