"""Two sessions at once: one winner, and no wait on the survey row."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    AnswerRating,
    RatingAlreadyAnswered,
    RatingFilter,
    RatingSubject,
    RatingUnavailable,
    answer_rating,
    ensure_rating_survey,
    rating_summary,
    withdraw_rating,
)
from pg_fixtures import add_tenant, tenant_session
from rating_support import T0, TICKET, ask, enable
from sqlalchemy import text
from sqlalchemy.engine import Engine

SUBJECT = RatingSubject(TICKET, "T-1")


def _committed_request(app_engine: Engine, admin_engine: Engine, count: int = 1):
    tenant = add_tenant(admin_engine, "race")
    scope = TenantScope(tenant)
    setup = tenant_session(app_engine, tenant)
    enable(setup, scope)
    for n in range(count):
        ask(setup, scope, f"T-{n + 1}")
    survey = ensure_rating_survey(setup, scope=scope)
    setup.commit()
    setup.close()
    return tenant, scope, survey


def test_two_answers_at_once_one_wins(app_engine: Engine, admin_engine: Engine) -> None:
    tenant, scope, _ = _committed_request(app_engine, admin_engine)
    first = tenant_session(app_engine, tenant)
    answer_rating(
        first,
        scope=scope,
        command=AnswerRating(rating=5, at=T0, subject=SUBJECT),
    )  # holds the request row, not yet committed
    outcome: list[object] = []

    def second() -> None:
        session = tenant_session(app_engine, tenant)
        try:
            answer_rating(
                session,
                scope=scope,
                command=AnswerRating(rating=1, at=T0, subject=SUBJECT),
            )
            session.commit()
            outcome.append("answered")
        except RatingAlreadyAnswered:
            session.rollback()
            outcome.append("already")
        finally:
            session.close()

    thread = threading.Thread(target=second)
    thread.start()
    time.sleep(0.7)
    assert outcome == []  # it waits for the first to finish
    first.commit()
    first.close()
    thread.join(10)
    assert outcome == ["already"]
    check = tenant_session(app_engine, tenant)
    assert check.execute(
        text("SELECT rating FROM mod_surveys.survey_responses")
    ).scalars().all() == [5]
    check.close()


def test_withdraw_and_answer_at_once_one_wins(
    app_engine: Engine, admin_engine: Engine
) -> None:
    tenant, scope, _ = _committed_request(app_engine, admin_engine)
    first = tenant_session(app_engine, tenant)
    answer_rating(
        first, scope=scope, command=AnswerRating(rating=4, at=T0, subject=SUBJECT)
    )
    result: list[int] = []

    def withdraw() -> None:
        session = tenant_session(app_engine, tenant)
        result.append(
            withdraw_rating(
                session, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0
            )
        )
        session.commit()
        session.close()

    thread = threading.Thread(target=withdraw)
    thread.start()
    time.sleep(0.7)
    first.commit()
    first.close()
    thread.join(10)
    assert result == [0]  # the answer won; nothing left to withdraw
    check = tenant_session(app_engine, tenant)
    summary = rating_summary(check, scope=scope, filter=RatingFilter())
    assert (summary.answered, summary.withdrawn) == (1, 0)
    check.close()


def test_a_withdrawn_request_cannot_then_be_answered(
    app_engine: Engine, admin_engine: Engine
) -> None:
    tenant, scope, _ = _committed_request(app_engine, admin_engine)
    first = tenant_session(app_engine, tenant)
    assert (
        withdraw_rating(
            first, scope=scope, subject_type=TICKET, subject_id="T-1", at=T0
        )
        == 1
    )
    outcome: list[str] = []

    def answer() -> None:
        session = tenant_session(app_engine, tenant)
        try:
            answer_rating(
                session,
                scope=scope,
                command=AnswerRating(rating=4, at=T0, subject=SUBJECT),
            )
            outcome.append("answered")
        except RatingUnavailable:
            outcome.append("unavailable")
        finally:
            session.rollback()
            session.close()

    thread = threading.Thread(target=answer)
    thread.start()
    time.sleep(0.7)
    first.commit()
    first.close()
    thread.join(10)
    assert outcome == ["unavailable"]


@pytest.mark.parametrize("answers", [200])
def test_two_hundred_answers_do_not_wait_on_one_row(
    app_engine: Engine, admin_engine: Engine, answers: int
) -> None:
    tenant, scope, survey = _committed_request(app_engine, admin_engine, answers)
    holder = tenant_session(app_engine, tenant)
    # Someone holds the survey row for the whole run, as a general survey does
    # when it recounts its totals (a plain UPDATE: row locked, key not changed).
    holder.execute(
        text(
            "UPDATE mod_surveys.surveys SET total_responses = total_responses "
            "WHERE id = :id"
        ),
        {"id": survey},
    )
    worker = tenant_session(app_engine, tenant)
    worker.execute(text("SET LOCAL lock_timeout = '500ms'"))
    started = time.monotonic()
    for n in range(answers):
        answer_rating(
            worker,
            scope=scope,
            command=AnswerRating(
                rating=1 + n % 5,
                at=T0 + timedelta(seconds=n),
                subject=RatingSubject(TICKET, f"T-{n + 1}"),
            ),
        )
    worker.commit()  # no lock timeout was raised on the held survey row
    elapsed = time.monotonic() - started
    holder.rollback()
    holder.close()
    worker.close()
    check = tenant_session(app_engine, tenant)
    summary = rating_summary(check, scope=scope, filter=RatingFilter())
    check.close()
    assert summary.answered == answers
    assert elapsed < 60
