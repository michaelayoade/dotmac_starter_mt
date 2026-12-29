"""D-1788: activities and tracks are made and changed on their own lists, through
the module's own commands (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.testing.samples import resource_of_kind
from dotmac_learning import records, references, tracks
from dotmac_learning.manifest import module


def _ctx():
    return SimpleNamespace(db=object(), tenant_id=uuid4(), now=datetime.now(UTC))


def _spec(kind: str):
    assert module.code == "learning"
    return resource_of_kind(kind).kind.declared.spec


class _Held:
    def __init__(self, record_id) -> None:
        self.id = record_id


@pytest.mark.parametrize(
    ("kind", "right"),
    [
        ("learning_activity", "learning.activity.change"),
        ("learning_track", "learning.track.change"),
    ],
)
def test_new_and_change_stand_on_the_list(kind, right) -> None:
    spec = _spec(kind)
    assert right in spec.action("create").permission
    assert spec.action("change").permission == right


def test_a_bank_and_its_pin_are_not_offered() -> None:
    spec = _spec("learning_activity")
    for code in ("create", "change"):
        offered = {f.name for f in spec.action(code).fields}
        assert not offered & {"bank_id", "bank_version_id"}


def _activity(**more):
    return {
        "title": "Routing",
        "type": "mcq_test",
        "grading": "auto",
        "assessment_mode": "graded",
        "course": str(uuid4()),
        "pass_mark": "0.5",
        "grade_weight": "1",
        **more,
    }


def test_new_calls_the_modules_own_command(monkeypatch) -> None:
    made, sent = uuid4(), []
    course = uuid4()
    monkeypatch.setattr(references, "get_course", lambda *a, **k: _Held(course))
    monkeypatch.setattr(
        references,
        "create_activity_identity",
        lambda db, payload: sent.append(payload) or made,
    )
    assert records.new_activity(_ctx(), uuid4(), _activity()) == made
    assert (sent[0].course_id, sent[0].pass_threshold, sent[0].weight) == (
        course,
        0.5,
        1.0,
    )


@pytest.mark.parametrize(
    "wrong", [{"pass_mark": "1.5"}, {"grade_weight": "0"}, {"grade_weight": "-1"}]
)
def test_a_mark_or_weight_out_of_bounds_is_refused(wrong) -> None:
    with pytest.raises(ConflictError):
        records.new_activity(_ctx(), uuid4(), _activity(**wrong))


def test_how_answers_are_shown_is_said() -> None:
    values = _activity()
    del values["assessment_mode"]
    with pytest.raises(FieldErrors):
        records.new_activity(_ctx(), uuid4(), values)


def test_change_goes_through_the_command_that_guards_the_policy(monkeypatch) -> None:
    def refuse(db, payload):
        raise ValueError("scoring_policy cannot change")

    monkeypatch.setattr(references, "patch_activity", refuse)
    with pytest.raises(ConflictError):
        records.change_activity(_ctx(), str(uuid4()), {"scoring_policy": "latest"})


def test_a_new_track_is_the_classs_with_its_first_course(monkeypatch) -> None:
    course, cohort, made = uuid4(), uuid4(), uuid4()
    sent = []
    monkeypatch.setattr(references, "get_course", lambda *a, **k: _Held(course))
    monkeypatch.setattr(
        tracks,
        "create_cohort_track",
        lambda db, payload: sent.append(payload) or _Held(made),
    )
    values = {
        "name": "Field",
        "gating_mode": "previous",
        "class": str(cohort),
        "course": str(course),
    }
    assert records.new_track(_ctx(), uuid4(), values) == made
    assert sent[0].cohort_id == cohort and sent[0].course_ids == (course,)
    assert sent[0].pacing_default_open is False


def test_a_track_keeps_a_name(monkeypatch) -> None:
    row = SimpleNamespace(name="Field", gating_mode="previous")
    monkeypatch.setattr(records, "_mine", lambda *a: row)
    with pytest.raises(ConflictError):
        records.change_track(_ctx(), str(uuid4()), {"name": "  "})
    assert row.name == "Field"
