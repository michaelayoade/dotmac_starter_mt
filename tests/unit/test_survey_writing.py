"""Writing a survey and reading its results."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_surveys.screens import writing


def _ctx(row, answers=()):
    db = SimpleNamespace(
        get=lambda *_a, **_k: row,
        execute=lambda _q: SimpleNamespace(
            all=lambda: list(answers), one=lambda: (2, 1)
        ),
    )
    return SimpleNamespace(db=db, tenant_id=row.tenant_id)


def _survey(**more):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        purpose="survey",
        status="draft",
        anonymous=False,
        created_at=datetime(2031, 3, 3, tzinfo=UTC),
        questions=[{"key": "q1", "type": "free_text", "label": "Why"}],
        **more,
    )


def test_questions_are_fixed_after_publishing() -> None:
    row = _survey()
    row.status = "active"
    with pytest.raises(ActionRefused):
        writing.add_question(_ctx(row), row.id, {"type": "rating", "label": "x"})


def test_the_rating_survey_is_not_written_here() -> None:
    row = _survey()
    row.purpose = "rating"
    with pytest.raises(ActionRefused):
        writing.invite(_ctx(row), row.id, {"person": str(uuid4())})


def test_few_anonymous_answers_are_not_shown(monkeypatch) -> None:
    monkeypatch.setattr(writing, "resolve", lambda *_a, **_k: 5)
    row = _survey()
    row.anonymous = True
    answers = [({"q1": "made up"}, datetime(2031, 3, 4, tzinfo=UTC))]
    shown = writing.result_entries(_ctx(row, answers), str(row.id), limit=20, offset=0)
    assert [entry.id for entry in shown] == ["few"]


def test_results_say_how_many_were_asked(monkeypatch) -> None:
    monkeypatch.setattr(writing, "resolve", lambda *_a, **_k: 5)
    row = _survey()
    answers = [({"q1": "made up"}, datetime(2031, 3, 4, tzinfo=UTC))]
    shown = writing.result_entries(_ctx(row, answers), str(row.id), limit=20, offset=0)
    assert shown[0].text == "Asked 2, answered 1 of them; 1 answers in all"
