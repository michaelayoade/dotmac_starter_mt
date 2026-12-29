"""The open link and anonymous surveys (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_surveys.contracts import (
    Answer,
    InvitationUnavailable,
    Question,
    QuestionType,
    ResponseSubmission,
    SurveyDefinition,
    SurveyStatus,
)
from dotmac_surveys.models import SurveyInvitation, SurveyResponse
from dotmac_surveys.screens import open_link, writing
from dotmac_surveys.service import (
    create_survey,
    open_invitation,
    submit_invited_response,
    transition_survey_status,
)

_QUESTIONS = (
    Question("score", QuestionType.RATING, "Score"),
    Question("note", QuestionType.FREE_TEXT, "Note", required=False),
)


def _survey(db, tenant, *, anonymous: bool):
    row = create_survey(
        db,
        tenant_id=tenant,
        definition=SurveyDefinition(
            name="How was it", questions=_QUESTIONS, anonymous=anonymous
        ),
    )
    return transition_survey_status(
        db,
        tenant_id=tenant,
        survey_id=row.id,
        expected=SurveyStatus.DRAFT,
        requested=SurveyStatus.ACTIVE,
    )


def _token(db, tenant, survey) -> str:
    return open_link._begin(db, tenant, survey.id, {}).go_to.partition("#")[2]


def _answer(db, tenant, token: str, *, note: str = "") -> None:
    answers = [Answer("score", "4")] + ([Answer("note", note)] if note else [])
    submit_invited_response(
        db,
        tenant_id=tenant,
        token=token,
        submission=ResponseSubmission(tuple(answers), datetime.now(UTC)),
    )


def _close(db, tenant, survey) -> None:
    transition_survey_status(
        db,
        tenant_id=tenant,
        survey_id=survey.id,
        expected=SurveyStatus.ACTIVE,
        requested=SurveyStatus.CLOSED,
    )


def _results(db, tenant, survey, monkeypatch):
    monkeypatch.setattr(writing, "_seen", lambda *a: survey)
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    return writing.result_entries(ctx, str(survey.id), limit=50, offset=0)


def test_the_link_shows_the_survey_and_nothing_anybody_answered(db, tenant) -> None:
    survey = _survey(db, tenant, anonymous=False)
    _answer(db, tenant, _token(db, tenant, survey), note="only mine")
    assert set(open_link._show(db, tenant, survey.id)) == {"name", "description"}


def test_each_press_gets_its_own_answer_that_is_taken_once(db, tenant) -> None:
    survey = _survey(db, tenant, anonymous=False)
    first, second = _token(db, tenant, survey), _token(db, tenant, survey)
    assert first != second
    _answer(db, tenant, first)
    with pytest.raises(InvitationUnavailable):
        open_invitation(db, tenant_id=tenant, token=first, at=datetime.now(UTC))
    with pytest.raises(InvitationUnavailable):
        _answer(db, tenant, first)
    _answer(db, tenant, second)


def test_an_anonymous_answer_is_tied_to_no_link_and_no_time(db, tenant) -> None:
    survey = _survey(db, tenant, anonymous=True)
    _answer(db, tenant, _token(db, tenant, survey), note="x")
    held = db.scalar(
        sa.select(SurveyResponse).where(SurveyResponse.survey_id == survey.id)
    )
    assert held.invitation_id is None
    asked = db.scalar(
        sa.select(SurveyInvitation).where(SurveyInvitation.survey_id == survey.id)
    )
    for moment in (held.submitted_at, held.created_at, asked.completed_at):
        assert moment.astimezone(UTC).time() == datetime.min.time()


@pytest.mark.parametrize(("answers", "shown"), [(4, False), (5, True)])
def test_anonymous_results_wait_for_closing_and_five_answers(
    db, tenant, monkeypatch, answers: int, shown: bool
) -> None:
    survey = _survey(db, tenant, anonymous=True)
    for _ in range(answers):
        _answer(db, tenant, _token(db, tenant, survey))
    assert survey.avg_rating is None
    assert [e.id for e in _results(db, tenant, survey, monkeypatch)] == ["few"]
    _close(db, tenant, survey)
    assert (survey.avg_rating is not None) is shown
    ids = [e.id for e in _results(db, tenant, survey, monkeypatch)]
    assert (ids != ["few"]) is shown


def test_one_written_answer_among_many_is_not_shown(db, tenant, monkeypatch) -> None:
    survey = _survey(db, tenant, anonymous=True)
    for place in range(6):
        _answer(db, tenant, _token(db, tenant, survey), note="" if place else "me")
    _close(db, tenant, survey)
    said = _results(db, tenant, survey, monkeypatch)
    assert all(entry.text != "me" for entry in said)
    assert any("fewer than 5" in entry.text for entry in said)


def test_a_named_survey_shows_what_it_has(db, tenant, monkeypatch) -> None:
    survey = _survey(db, tenant, anonymous=False)
    _answer(db, tenant, _token(db, tenant, survey), note="me")
    said = _results(db, tenant, survey, monkeypatch)
    assert any(entry.text == "me" for entry in said)
