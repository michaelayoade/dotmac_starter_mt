"""A clock keeps the team and category it had when it finished, so a past
period does not move when a ticket is changed later."""

from __future__ import annotations

import pytest
from clock_support import RES, TICKET_STOPS, at, policy, start, subject, target
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockStatus,
    ImportClock,
    Period,
    cancel_clock,
    clock_for,
    finish_clock,
    import_clock,
    results,
    retarget,
)
from dotmac_response_obligations.models import ResponseClock
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError


def _facts(team, category=None, sub=None):
    return ClockFacts(
        priority="normal",
        team=team,
        categories=(CategorySelection("ticket", category, sub),) if category else (),
    )


def _row(db, ref):
    return db.scalar(
        select(ResponseClock)
        .where(ResponseClock.subject_reference == ref)
        .execution_options(populate_existing=True)
    )


@pytest.fixture
def pid(db, scope):
    p = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, p, 8)
    return p


def test_the_team_and_category_are_kept_from_the_start(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net", "down"))
    row = _row(db, "A")
    assert (row.team_ref, row.category_ref) == ("team-1", "down")  # deepest code


def test_they_follow_the_ticket_while_it_runs(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    retarget(db, scope=scope, subject=subject("A"), kind=RES,
             facts=_facts("team-2", "radio"), at=at(1))  # fmt: skip
    row = _row(db, "A")
    assert (row.team_ref, row.category_ref) == ("team-2", "radio")


def test_finishing_fixes_the_value_at_that_moment(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2),
                 facts=_facts("team-3", "billing"))  # fmt: skip
    row = _row(db, "A")
    assert row.status is ClockStatus.MET
    assert (row.team_ref, row.category_ref) == ("team-3", "billing")


def test_cancelling_fixes_it_too(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    cancel_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2),
                 reason="merged", facts=_facts("team-1", "net"))  # fmt: skip
    assert _row(db, "A").status is ClockStatus.CANCELLED


def test_a_finished_clock_is_not_changed_by_a_later_retarget(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2))
    retarget(db, scope=scope, subject=subject("A"), kind=RES,
             facts=_facts("team-9", "other"), at=at(3))  # fmt: skip
    row = _row(db, "A")
    assert (row.team_ref, row.category_ref) == ("team-1", "net")


def test_the_database_refuses_to_change_a_finished_clocks_team_or_category(
    db, scope, pid
):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    finish_clock(db, scope=scope, subject=subject("A"), kind=RES, at=at(2))
    row = _row(db, "A")
    row.team_ref = "team-9"
    with pytest.raises(DBAPIError):
        db.flush()
    db.rollback()


def test_results_group_by_the_clocks_own_team_and_category(db, scope, pid):
    for ref, team, cat in (
        ("A", "team-1", "net"),
        ("B", "team-1", "radio"),
        ("C", "team-2", "net"),
    ):
        start(db, scope, ref=ref, facts=_facts(team, cat))
        finish_clock(db, scope=scope, subject=subject(ref), kind=RES, at=at(2))
    period = Period(at(0), at(100))
    by_team = results(db, scope=scope, period=period, by="team")
    assert [(r.group, r.total) for r in by_team] == [("team-1", 2), ("team-2", 1)]
    by_cat = results(db, scope=scope, period=period, by="category")
    assert [(r.group, r.total) for r in by_cat] == [("net", 2), ("radio", 1)]


def test_an_imported_clock_brings_its_own_values_and_old_rows_have_none(db, scope, pid):
    import uuid

    cid = uuid.uuid4()
    import_clock(
        db, scope=scope,
        command=ImportClock(
            id=cid, policy_code="tickets", subject_reference="I-1", kind=RES,
            status=ClockStatus.ENDED, started_at=at(0), settled_at=at(1),
            team_ref="team-7", category_ref="net",
        ),
    )  # fmt: skip
    row = _row(db, "I-1")
    assert (row.team_ref, row.category_ref) == ("team-7", "net")
    import_clock(
        db, scope=scope,
        command=ImportClock(
            id=uuid.uuid4(), policy_code="tickets", subject_reference="I-2", kind=RES,
            status=ClockStatus.ENDED, started_at=at(0), settled_at=at(1),
        ),
    )  # fmt: skip
    assert _row(db, "I-2").team_ref is None
    rows = results(db, scope=scope, period=Period(at(0), at(100)), by="team")
    assert {r.group: r.total for r in rows} == {"team-7": 1, None: 1}


def test_a_clock_view_shows_them(db, scope, pid):
    start(db, scope, ref="A", facts=_facts("team-1", "net"))
    view = clock_for(db, scope=scope, subject=subject("A"), kind=RES)
    assert (view.team_ref, view.category_ref) == ("team-1", "net")
