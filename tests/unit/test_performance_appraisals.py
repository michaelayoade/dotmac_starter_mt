"""Appraisals: plain sums with the weights, names of ratings from a setting,
and who may write what by the definitions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import history_rights
from dotmac_performance import appraisals, manifest, rounds, settings

TENANT = uuid4()


def test_total_is_the_plain_weighted_sum_and_shows_its_working():
    total, working = appraisals.total(
        [(Decimal(60), Decimal(4)), (Decimal(40), Decimal(3))]
    )
    assert total == Decimal("3.60")
    assert working == "60% x 4 + 40% x 3"


@pytest.mark.parametrize(
    ("score", "rating", "name"),
    [("0", 1, "low"), ("2.4", 1, "low"), ("2.5", 2, "high"), ("5", 2, "high")],
)
def test_rating_takes_its_name_from_the_setting(score, rating, name):
    assert appraisals.rating_of(Decimal(score), 5, "low, high") == (rating, name)


def test_no_names_no_rating():
    assert appraisals.rating_of(Decimal(3), 5, "") == (0, "")


def test_months_of_service_counts_back():
    assert rounds._months_before(date(2027, 1, 31), 6) == date(2026, 7, 28)


def test_the_employee_is_shown_no_word_of_the_leader():
    (own,) = appraisals.Appraisal.__kind__.shown
    hidden = {"manager_score", "manager_summary", "advice", "final_score", "rating"}
    assert not hidden & set(own.fields)
    assert set(own.changes) == set(appraisals.SELF_FIELDS)
    (lines,) = appraisals.AppraisalArea.__kind__.shown
    assert not {"manager_score", "manager_words", "final_score"} & set(lines.fields)


def test_nobody_sees_who_gave_feedback_without_the_right():
    kind = appraisals.AppraisalFeedback.__kind__
    assert kind.read == appraisals.NAMES


def test_history_hides_the_records_a_module_names():
    # the rule that leaves them out: tests/unit/test_history_rights.py
    db = SimpleNamespace(scalars=lambda query: ["x"])
    found = appraisals.hidden_history(db, uuid4(), uuid4())
    assert found == {
        "mod_perf.appraisal_feedback": {"x"},
        "appraisal_feedback": {"x"},
    }


def test_staff_lists_hold_no_feedback_without_a_name():
    condition = manifest._feedback_barred(SimpleNamespace(person_id=uuid4()))
    assert "appraisal_feedback.anonymous IS" in str(condition)


def test_no_right_opens_the_name_of_who_wrote_without_one(monkeypatch):
    row = SimpleNamespace(
        id=uuid4(),
        anonymous=True,
        status="sent",
        score=None,
        strong_points="Kind",
        better=None,
        remarks=None,
    )
    appraisal = SimpleNamespace(
        id=uuid4(), tenant_id=TENANT, employee_id=uuid4(), created_at=None
    )
    counts = iter([3, 1])
    db = SimpleNamespace(
        get=lambda model, key: appraisal if model is appraisals.Appraisal else None,
        scalar=lambda query: next(counts),
        scalars=lambda query: [row],
    )
    monkeypatch.setattr(appraisals, "is_me", lambda ctx, who: False)
    monkeypatch.setattr(appraisals, "resolve", lambda *a, **k: 3)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, can=lambda code: True)
    number, answer = appraisals._feedback(ctx, str(appraisal.id), limit=10, offset=0)
    assert (number.who, number.text) == ("Without a name", "1 asked, not answered")
    assert (answer.who, answer.text) == ("Without a name", "Kind")


def test_the_history_holds_no_line_of_feedback_without_a_name():
    assert "appraisal_feedback" in history_rights._UNNAMED


def test_fewer_than_three_is_no_minimum():
    assert settings.FEWEST_UNNAMED.min_value == 3
