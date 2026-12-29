"""The rating commands against a real database with forced row security."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    AnswerRating,
    AskRating,
    InvalidAnswer,
    InvalidSurveyDefinition,
    InvitationStatus,
    RatingAlreadyAnswered,
    RatingFilter,
    RatingPage,
    RatingSubject,
    RatingUnavailable,
    SaveRatingSettings,
    StaleSurveyState,
    answer_rating,
    ensure_rating_survey,
    expire_due,
    issue_rating_link,
    rating_for,
    rating_rows,
    rating_settings,
    rating_summary,
    save_rating_settings,
    withdraw_rating,
)
from dotmac_surveys.models import Survey, SurveyInvitation, SurveyResponse
from rating_support import CONVERSATION, T0, TICKET, WORK_ORDER, ask, enable, facts
from sqlalchemy import func, select
from sqlalchemy.orm import Session

SUBJECT = RatingSubject(TICKET, "T-1")


def _answer(db: Session, scope: TenantScope, rating: int = 5, **kw: object):
    kw.setdefault("subject", SUBJECT)
    return answer_rating(
        db,
        scope=scope,
        command=AnswerRating(rating=rating, at=T0 + timedelta(hours=2), **kw),  # type: ignore[arg-type]
    )


# --- asking -----------------------------------------------------------------


def test_off_by_default_asks_nothing(db: Session, scope: TenantScope) -> None:
    assert rating_settings(db, scope=scope).enabled is False
    assert ask(db, scope) is None
    assert (
        db.scalar(select(Survey.id).where(Survey.tenant_id == scope.tenant_id)) is None
    )


def test_a_source_not_listed_asks_nothing(db: Session, scope: TenantScope) -> None:
    enable(db, scope, subjects=(TICKET,))
    assert ask(db, scope, subject_type=WORK_ORDER) is None
    assert ask(db, scope, subject_type=TICKET) is not None


def test_one_request_per_round(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    first = ask(db, scope, cycle="1")
    assert first is not None
    assert ask(db, scope, cycle="1") is None  # the same round again: already asked
    assert ask(db, scope, cycle="2") is not None  # a new round is a new request
    count = db.scalar(
        select(func.count(SurveyInvitation.id)).where(
            SurveyInvitation.tenant_id == scope.tenant_id
        )
    )
    assert count == 2


def test_no_customer_no_request(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    assert ask(db, scope, customer_ref=None) is None
    assert rating_for(db, scope=scope, subject=SUBJECT) is None


def test_asking_never_touches_the_survey_counters(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope)
    survey = db.get(Survey, ensure_rating_survey(db, scope=scope))
    assert survey is not None
    assert (survey.total_invited, survey.total_responses) == (0, 0)
    assert survey.purpose == "rating" and survey.status == "active"


def test_ensure_rating_survey_is_one_per_tenant(
    db: Session, scope: TenantScope
) -> None:
    first = ensure_rating_survey(db, scope=scope)
    assert ensure_rating_survey(db, scope=scope) == first


def test_expiry_follows_the_setting(db: Session, scope: TenantScope) -> None:
    enable(db, scope, expires_days=7)
    request = ask(db, scope)
    row = db.get(SurveyInvitation, request)
    assert row is not None and row.expires_at == T0 + timedelta(days=7)


# --- answering --------------------------------------------------------------


def test_answer_once(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    ask(db, scope)
    view = _answer(db, scope, 4, comment="  quick  ", by_kind="customer", via="portal")
    assert (view.rating, view.comment, view.by_kind, view.via) == (
        4,
        "quick",
        "customer",
        "portal",
    )
    assert view.state is InvitationStatus.COMPLETED
    with pytest.raises(RatingAlreadyAnswered):
        _answer(db, scope, 5)
    stored = db.scalars(
        select(SurveyResponse).where(SurveyResponse.tenant_id == scope.tenant_id)
    ).all()
    assert [r.rating for r in stored] == [4]


def test_answer_needs_a_pending_request(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    with pytest.raises(RatingUnavailable):
        _answer(db, scope)


def test_rating_must_be_within_the_scale(db: Session, scope: TenantScope) -> None:
    enable(db, scope, scale=3, positive_from=3)
    ask(db, scope)
    for bad in (0, 4, -1):
        with pytest.raises(InvalidAnswer):
            _answer(db, scope, bad)
    assert _answer(db, scope, 3).rating == 3


def test_comments_can_be_switched_off(db: Session, scope: TenantScope) -> None:
    enable(db, scope, comment_allowed=False)
    ask(db, scope)
    with pytest.raises(InvalidAnswer):
        _answer(db, scope, 4, comment="no")
    assert _answer(db, scope, 4).comment is None


def test_a_long_comment_is_cut_to_the_stored_length(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope)
    assert len(_answer(db, scope, 4, comment="x" * 3000).comment or "") == 2000


def test_answer_needs_exactly_one_way_to_name_the_request() -> None:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    with pytest.raises(InvalidAnswer):
        AnswerRating(rating=4, at=now)
    with pytest.raises(InvalidAnswer):
        AnswerRating(rating=4, at=now, token="t", subject=SUBJECT)  # noqa: S106


# --- links: only a digest is stored -------------------------------------------


def test_the_link_is_stored_as_a_digest_only(
    db: Session, scope: TenantScope, admin_engine
) -> None:
    enable(db, scope)
    request = ask(db, scope)
    token = issue_rating_link(db, scope=scope, subject=SUBJECT, at=T0)
    assert token and len(token) >= 32
    row = db.get(SurveyInvitation, request)
    assert row is not None
    assert row.token_secret_sealed is None
    assert row.token_digest is not None and len(row.token_digest) == 64
    assert token != row.token_digest
    # Nothing in the row holds the token itself.
    for column in SurveyInvitation.__table__.columns:
        value = getattr(row, column.key)
        assert not isinstance(value, str) or token not in value, column.key
    view = answer_rating(
        db,
        scope=scope,
        command=AnswerRating(rating=5, at=T0, token=token, via="link"),
    )
    assert view.rating == 5 and view.subject == SUBJECT


def test_a_new_link_replaces_the_old_one(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    ask(db, scope)
    old = issue_rating_link(db, scope=scope, subject=SUBJECT, at=T0)
    new = issue_rating_link(db, scope=scope, subject=SUBJECT, at=T0)
    assert old != new
    with pytest.raises(RatingUnavailable):
        answer_rating(db, scope=scope, command=AnswerRating(rating=5, at=T0, token=old))
    assert (
        answer_rating(
            db, scope=scope, command=AnswerRating(rating=5, at=T0, token=new)
        ).rating
        == 5
    )


def test_an_unknown_or_expired_link_is_unavailable(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope, expires_days=1)
    ask(db, scope)
    token = issue_rating_link(db, scope=scope, subject=SUBJECT, at=T0)
    with pytest.raises(RatingUnavailable):
        answer_rating(
            db,
            scope=scope,
            command=AnswerRating(rating=5, at=T0, token="nope"),  # noqa: S106
        )
    with pytest.raises(RatingUnavailable):
        answer_rating(
            db,
            scope=scope,
            command=AnswerRating(rating=5, at=T0 + timedelta(days=2), token=token),
        )
    assert (
        issue_rating_link(db, scope=scope, subject=SUBJECT, at=T0 + timedelta(days=2))
        is None
    )


def test_the_digest_is_unique_per_tenant(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    ask(db, scope, "T-1")
    ask(db, scope, "T-2")
    constraint = [c.name for c in SurveyInvitation.__table__.constraints if c.name]
    assert "uq_survey_invitations_token_digest" in constraint


# --- reopening -----------------------------------------------------------------


def test_reopen_withdraws_unanswered_and_asks_again(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope, cycle="1")
    assert (
        withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0)
        == 1
    )
    assert (
        rating_for(db, scope=scope, subject=SUBJECT).state is InvitationStatus.WITHDRAWN
    )  # type: ignore[union-attr]
    with pytest.raises(RatingUnavailable):
        _answer(db, scope)
    assert ask(db, scope, cycle="2", at=T0 + timedelta(hours=1)) is not None
    assert _answer(db, scope, 4).rating == 4
    # An answered rating is not withdrawn by a later reopen.
    assert (
        withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0)
        == 0
    )
    latest = rating_for(db, scope=scope, subject=SUBJECT)
    assert latest is not None and latest.cycle_key == "2"


def test_withdraw_is_only_for_the_named_subject(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope, "T-1")
    ask(db, scope, "T-2")
    assert (
        withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0)
        == 1
    )
    other = rating_for(db, scope=scope, subject=RatingSubject(TICKET, "T-2"))
    assert other is not None and other.state is InvitationStatus.PENDING


# --- names stay ----------------------------------------------------------------


def test_names_stay_after_reassignment(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    ask(db, scope, "T-1", rated_label="Agent Ada", team_label="North team")
    # The same people and team are named differently on a later request.
    ask(db, scope, "T-2", rated_label="Ada Renamed", team_label="Team Renamed")
    first = rating_for(db, scope=scope, subject=SUBJECT)
    assert first is not None
    assert first.facts.rated_label == "Agent Ada"
    assert first.facts.team_label == "North team"
    second = rating_for(db, scope=scope, subject=RatingSubject(TICKET, "T-2"))
    assert second is not None and second.facts.rated_label == "Ada Renamed"


# --- expiring ------------------------------------------------------------------


def test_expire_due_expires_once(db: Session, scope: TenantScope) -> None:
    enable(db, scope, expires_days=1)
    for n in range(5):
        ask(db, scope, f"T-{n}")
    assert expire_due(db, scope=scope, now=T0 + timedelta(hours=5), limit=10) == 0
    later = T0 + timedelta(days=2)
    assert expire_due(db, scope=scope, now=later, limit=3) == 3
    assert expire_due(db, scope=scope, now=later, limit=3) == 2
    assert expire_due(db, scope=scope, now=later, limit=3) == 0
    with pytest.raises(RatingUnavailable):
        _answer(db, scope)


# --- summary keeps the number asked --------------------------------------------


def test_summary_keeps_number_asked(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    for n, rating in enumerate((5, 4, 2)):
        ask(db, scope, f"T-{n}")
        _answer(db, scope, rating, subject=RatingSubject(TICKET, f"T-{n}"))
    ask(db, scope, "T-9")  # asked, not answered
    answered_only = RatingFilter(states=(InvitationStatus.COMPLETED,), rating=5)
    rows = rating_rows(db, scope=scope, filter=answered_only, page=RatingPage())
    assert rows.total == 1
    summary = rating_summary(db, scope=scope, filter=answered_only)
    assert (summary.asked, summary.answered) == (4, 3)
    assert summary.positive == 2
    assert summary.counts == {1: 0, 2: 1, 3: 0, 4: 1, 5: 1}
    assert summary.response_rate == 75


def test_withdrawn_is_not_asked(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    ask(db, scope, "T-1")
    ask(db, scope, "T-2")
    withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0)
    summary = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (summary.asked, summary.withdrawn) == (1, 1)


def test_an_empty_report_has_no_percentages(db: Session, scope: TenantScope) -> None:
    summary = rating_summary(db, scope=scope, filter=RatingFilter())
    assert summary.asked == 0
    assert summary.average is None
    assert summary.positive_percent is None and summary.response_rate is None


# --- three sources, one report --------------------------------------------------


def test_three_sources_one_report(db: Session, scope: TenantScope) -> None:
    enable(db, scope)
    for kind, sid, cycle, rating in (
        (TICKET, "T-1", "1", 5),
        (CONVERSATION, "C-1", "r-7", 3),
        (WORK_ORDER, "J-1", "J-1", 4),
    ):
        assert ask(db, scope, sid, subject_type=kind, cycle=cycle) is not None
        _answer(db, scope, rating, subject=RatingSubject(kind, sid))
    summary = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (summary.asked, summary.answered, summary.positive) == (3, 3, 2)
    rows = rating_rows(db, scope=scope, filter=RatingFilter(), page=RatingPage())
    assert {r.subject.subject_type for r in rows.rows} == {
        TICKET,
        CONVERSATION,
        WORK_ORDER,
    }
    only = rating_rows(
        db,
        scope=scope,
        filter=RatingFilter(subject_types=(WORK_ORDER,)),
        page=RatingPage(),
    )
    assert [r.rating for r in only.rows] == [4]


# --- settings --------------------------------------------------------------------


def test_settings_default_then_versioned(db: Session, scope: TenantScope) -> None:
    default = rating_settings(db, scope=scope)
    assert (default.enabled, default.scale, default.positive_from) == (False, 5, 4)
    assert default.version == 0 and default.subjects == ()
    saved = save_rating_settings(
        db, scope=scope, command=SaveRatingSettings(enabled=True, subjects=(TICKET,))
    )
    assert saved.version == 1
    with pytest.raises(StaleSurveyState):
        save_rating_settings(
            db,
            scope=scope,
            command=SaveRatingSettings(enabled=False, expected_version=7),
        )
    again = save_rating_settings(
        db,
        scope=scope,
        command=SaveRatingSettings(enabled=False, expected_version=1),
    )
    assert again.version == 2 and again.enabled is False


def test_a_second_first_save_is_stale(db: Session, scope: TenantScope) -> None:
    save_rating_settings(db, scope=scope, command=SaveRatingSettings(enabled=True))
    with pytest.raises(StaleSurveyState):
        save_rating_settings(db, scope=scope, command=SaveRatingSettings(enabled=True))


@pytest.mark.parametrize(
    "bad",
    [
        {"scale": 1},
        {"scale": 6},
        {"scale": 3, "positive_from": 4},
        {"positive_from": 0},
        {"expires_days": 0},
        {"subjects": ("a", "a")},
        {"subjects": ("",)},
    ],
)
def test_settings_are_bounded(bad: dict[str, object]) -> None:
    with pytest.raises(InvalidSurveyDefinition):
        SaveRatingSettings(enabled=True, **bad)  # type: ignore[arg-type]


def test_facts_are_checked_for_length() -> None:
    with pytest.raises(InvalidSurveyDefinition):
        facts(asked_via="x" * 31)


def test_ask_dates_must_have_a_zone() -> None:
    from datetime import datetime

    with pytest.raises(InvalidSurveyDefinition):
        AskRating(
            subject=SUBJECT,
            cycle_key="1",
            at=datetime(2026, 1, 1),
            finished_at=T0,
        )


def test_tenant_scope_is_required(db: Session) -> None:
    with pytest.raises(TypeError):
        rating_settings(db, scope=uuid.uuid4())  # type: ignore[arg-type]


# --- review fixes ---------------------------------------------------------------


def test_a_fractional_rating_is_refused_not_rounded(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope)
    for bad in (4.5, True, "4", 4.0000001):
        with pytest.raises(InvalidAnswer):
            AnswerRating(rating=bad, at=T0, subject=SUBJECT)  # type: ignore[arg-type]
    assert AnswerRating(rating=4.0, at=T0, subject=SUBJECT).rating == 4  # type: ignore[arg-type]
    assert _answer(db, scope, 4.0).rating == 4  # type: ignore[arg-type]


def test_the_same_cycle_after_a_withdrawal_asks_nothing_new(
    db: Session, scope: TenantScope
) -> None:
    """A cycle is asked once, whatever became of the request (spec: None means
    off, no customer, or already asked for this cycle). A reopen is a new cycle."""
    enable(db, scope)
    first = ask(db, scope, cycle="1")
    assert first is not None
    assert (
        withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0)
        == 1
    )
    assert ask(db, scope, cycle="1", at=T0 + timedelta(hours=1)) is None
    assert (
        db.scalar(select(func.count()).select_from(SurveyInvitation)) == 1
    )  # no second request
    with pytest.raises(RatingUnavailable):
        _answer(db, scope)
    assert ask(db, scope, cycle="2", at=T0 + timedelta(hours=1)) is not None


def test_who_answered_is_kept_as_a_neutral_reference(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope)
    ask(db, scope)
    view = _answer(db, scope, 5, by_ref="person-77", by_kind="staff", via="phone")
    assert (view.by_ref, view.by_kind, view.via) == ("person-77", "staff", "phone")
    again = rating_for(db, scope=scope, subject=SUBJECT)
    assert again is not None and again.by_ref == "person-77"
    ask(db, scope, "T-2")
    assert _answer(db, scope, 3, subject=RatingSubject(TICKET, "T-2")).by_ref is None
    with pytest.raises(InvalidSurveyDefinition):
        AnswerRating(rating=3, at=T0, subject=SUBJECT, by_ref="x" * 181)


def test_changing_the_settings_never_moves_a_past_answer(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope, scale=5, positive_from=4)
    ask(db, scope, "T-1", finished=T0)
    ask(db, scope, "T-2", finished=T0)
    _answer(db, scope, 4)  # positive when asked (line 4)
    before = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (before.answered, before.positive) == (1, 1)
    # The line goes up and the scale down.
    enable(db, scope, scale=3, positive_from=3)
    after = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (after.answered, after.positive) == (1, 1)  # the old answer stays positive
    assert after.counts[4] == 1 and max(after.counts) == 5
    # The request asked under scale 5 still takes a 5; a new one is held to 3.
    assert _answer(db, scope, 5, subject=RatingSubject(TICKET, "T-2")).rating == 5
    ask(db, scope, "T-3", finished=T0)
    with pytest.raises(InvalidAnswer):
        _answer(db, scope, 4, subject=RatingSubject(TICKET, "T-3"))
    assert _answer(db, scope, 3, subject=RatingSubject(TICKET, "T-3")).rating == 3
    final = rating_summary(db, scope=scope, filter=RatingFilter())
    # 4 and 5 were positive under line 4; 3 under line 3.
    assert (final.answered, final.positive) == (3, 3)
    row = db.scalars(select(SurveyInvitation).order_by(SurveyInvitation.asked_at)).all()
    assert [(r.scale_at_ask, r.positive_from_at_ask) for r in row] == [
        (5, 4),
        (5, 4),
        (3, 3),
    ]


def test_the_view_gives_the_scale_it_was_asked_under(
    db: Session, scope: TenantScope
) -> None:
    enable(db, scope, scale=4, positive_from=3)
    ask(db, scope)
    view = rating_for(db, scope=scope, subject=SUBJECT)
    assert view is not None and (view.scale, view.positive_from) == (4, 3)
    enable(db, scope, scale=5, positive_from=5)
    assert _answer(db, scope, 4).scale == 4
    with pytest.raises(InvalidAnswer):
        ask(db, scope, "T-2")
        _answer(db, scope, 6, subject=RatingSubject(TICKET, "T-2"))


def test_a_month_with_only_withdrawn_requests_is_left_out(
    db: Session, scope: TenantScope
) -> None:
    from datetime import UTC, datetime

    from dotmac_surveys import rating_by

    enable(db, scope)
    ask(db, scope, "T-1", finished=datetime(2026, 3, 5, tzinfo=UTC))
    ask(db, scope, "T-2", finished=datetime(2026, 4, 5, tzinfo=UTC))
    withdraw_rating(db, scope=scope, subject_type=TICKET, subject_id="T-2", at=T0)
    months = rating_by(db, scope=scope, group="month", filter=RatingFilter())
    assert [m.key for m in months] == ["2026-03"]
    # Other groupings still show it: the request exists, it was just taken back.
    summary = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (summary.asked, summary.withdrawn) == (1, 1)
