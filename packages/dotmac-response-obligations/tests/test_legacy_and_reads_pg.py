"""The older command names, the reads, and the events."""

from __future__ import annotations

import pytest
from clock_support import HOUR, RES, at, policy, start, subject, target
from dotmac_response_obligations import (
    CancelClock,
    ClockFacts,
    ClockStatus,
    CompleteClock,
    Conflict,
    LateFilter,
    ObligationKind,
    ObligationPortsNotInstalled,
    Page,
    PauseClock,
    PauseReason,
    Period,
    RegisterPolicy,
    ResumeClock,
    SetTarget,
    StartClock,
    Subject,
    cancel_clock,
    clear_obligation_ports,
    clock_for,
    clock_select,
    clocks_for,
    complete_clock,
    finish_clock,
    late_clocks,
    next_check,
    pause_clock,
    register_policy,
    results,
    resume_clock,
    run_due,
    set_target,
    start_clock,
)
from dotmac_response_obligations.models import ResponseClockPause
from sqlalchemy import select

S = subject()


# ── the older names ─────────────────────────────────────────────────────────


def _legacy(db, scope, seconds=4 * HOUR):
    row = register_policy(
        db, scope=scope, command=RegisterPolicy("support", "Support", "conversation")
    )
    set_target(
        db,
        scope=scope,
        command=SetTarget(
            policy_id=row.id, kind=ObligationKind.FIRST_RESPONSE, target_seconds=seconds
        ),
    )
    set_target(
        db,
        scope=scope,
        command=SetTarget(
            policy_id=row.id,
            kind=ObligationKind.FIRST_RESPONSE,
            target_seconds=1800,
            priority="Urgent",
        ),
    )
    return row


def _legacy_start(db, scope, **kw):
    return start_clock(
        db,
        scope=scope,
        command=StartClock(
            policy_code="support",
            subject_reference=kw.pop("subject", "conv-1"),
            kind=ObligationKind.FIRST_RESPONSE,
            started_at=at(0),
            dedup_key=kw.pop("key", "c1"),
            **kw,
        ),
    )


def test_the_older_shape_of_policy_and_targets_still_works(db, scope) -> None:
    _legacy(db, scope)
    ordinary = _legacy_start(db, scope, subject="a", key="a")
    urgent = _legacy_start(db, scope, subject="b", key="b", priority="urgent")
    odd = _legacy_start(db, scope, subject="c", key="c", priority="chartreuse")
    assert ordinary.due_at == at(4) and urgent.due_at == at(0.5) and odd.due_at == at(4)


def test_a_legacy_pause_and_resume_move_the_due_time(db, scope) -> None:
    _legacy(db, scope)
    clock = _legacy_start(db, scope)
    pause_clock(
        db,
        scope=scope,
        command=PauseClock(clock.id, PauseReason.WAITING_ON_CUSTOMER, at(1)),
    )
    with pytest.raises(Conflict, match="already paused"):
        pause_clock(
            db,
            scope=scope,
            command=PauseClock(clock.id, PauseReason.WAITING_ON_CUSTOMER, at(1)),
        )
    row = resume_clock(db, scope=scope, command=ResumeClock(clock.id, at(3)))
    assert (
        row.due_at == at(6)
        and row.total_paused_seconds == 2 * HOUR
        and row.status is ClockStatus.RUNNING
    )
    assert db.scalar(select(ResponseClockPause.reason)) == "WAITING_ON_CUSTOMER"


def test_a_legacy_complete_counts_an_open_wait(db, scope) -> None:
    _legacy(db, scope)
    clock = _legacy_start(db, scope)
    pause_clock(
        db,
        scope=scope,
        command=PauseClock(clock.id, PauseReason.WAITING_ON_THIRD_PARTY, at(3)),
    )
    done = complete_clock(db, scope=scope, command=CompleteClock(clock.id, at(5)))
    assert done.status is ClockStatus.MET and done.due_at == at(6)


def test_a_legacy_late_complete_and_cancel(db, scope) -> None:
    _legacy(db, scope)
    clock = _legacy_start(db, scope)
    late = complete_clock(db, scope=scope, command=CompleteClock(clock.id, at(5)))
    assert late.status is ClockStatus.BREACHED and late.breached_at == at(4)
    with pytest.raises(Conflict, match="running or paused"):
        complete_clock(db, scope=scope, command=CompleteClock(clock.id, at(6)))
    other = _legacy_start(db, scope, subject="x", key="x")
    gone = cancel_clock(db, scope=scope, command=CancelClock(other.id, at(1), "merged"))
    assert gone.status is ClockStatus.CANCELLED and gone.settlement_reason == "merged"


def test_cancel_takes_one_form_or_the_other(db, scope) -> None:
    with pytest.raises(TypeError):
        cancel_clock(db, scope=scope)
    with pytest.raises(TypeError):
        cancel_clock(
            db,
            scope=scope,
            command=CancelClock(__import__("uuid").uuid4(), at(1), "x"),
            reason="y",
        )


def test_a_run_reports_what_became_late(db, scope) -> None:
    _legacy(db, scope)
    clock = _legacy_start(db, scope)
    swept = run_due(db, scope=scope, now=at(5), limit=100)
    assert swept.late == (clock.id,) and swept.warned == ()
    assert run_due(db, scope=scope, now=at(5), limit=100).late == ()


def test_no_target_means_no_clock_not_an_error(db, scope) -> None:
    register_policy(
        db, scope=scope, command=RegisterPolicy("support", "Support", "conversation")
    )
    assert _legacy_start(db, scope) is None


# ── events and ports ────────────────────────────────────────────────────────


def test_events_carry_round_and_revision(db, scope, events) -> None:
    pid = policy(db, scope, warning_seconds=HOUR)
    target(db, scope, pid, 4)
    start(db, scope)
    run_due(db, scope=scope, now=at(3.5), limit=5)
    run_due(db, scope=scope, now=at(5), limit=5)
    kinds = [e.event_type for e in events.events]
    assert kinds == [
        "response_obligations.obligation_at_risk.v1",
        "response_obligations.obligation_breached.v1",
    ]
    assert all(
        e.payload["round"] == 1 and e.payload["due_revision"] == 0
        for e in events.events
    )
    assert events.events[1].payload["dedup_key"].endswith(":r0")


def test_a_late_record_needs_the_installed_ports(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    start(db, scope)
    clear_obligation_ports()
    with pytest.raises(ObligationPortsNotInstalled):
        run_due(db, scope=scope, now=at(2), limit=5)


# ── reads ───────────────────────────────────────────────────────────────────


def test_batch_read_and_history(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 4)
    for ref in ("a", "b", "c"):
        start(db, scope, ref=ref)
    finish_clock(db, scope=scope, subject=subject("a"), kind=RES, at=at(1))
    got = clocks_for(
        db, scope=scope, subjects=[subject("a"), subject("b"), subject("zzz")]
    )
    assert set(got) == {subject("a"), subject("b")}
    assert got[subject("a")].status is ClockStatus.MET
    assert clocks_for(db, scope=scope, subjects=[]) == {}


def test_late_clocks_filter_and_page(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    target(db, scope, pid, 2, match_kind="priority", match_ref="low")
    for number in range(5):
        start(db, scope, ref=f"n{number}")
    start(db, scope, ref="low-1", facts=ClockFacts(priority="low"))
    run_due(db, scope=scope, now=at(3), limit=50)
    page = late_clocks(db, scope=scope, filter=LateFilter(), page=Page(limit=4))
    assert page.total == 6 and len(page.items) == 4
    rest = late_clocks(
        db, scope=scope, filter=LateFilter(), page=Page(limit=4, offset=4)
    )
    assert len(rest.items) == 2
    low = late_clocks(db, scope=scope, filter=LateFilter(priority="low"), page=Page())
    assert [c.subject_reference for c in low.items] == ["low-1"]
    finish_clock(db, scope=scope, subject=subject("n0"), kind=RES, at=at(4))
    assert late_clocks(db, scope=scope, filter=LateFilter(), page=Page()).total == 5
    assert (
        late_clocks(
            db, scope=scope, filter=LateFilter(include_finished=True), page=Page()
        ).total
        == 6
    )
    assert (
        late_clocks(
            db, scope=scope, filter=LateFilter(subject_type="other"), page=Page()
        ).total
        == 0
    )
    with pytest.raises(ValueError):
        late_clocks(db, scope=scope, filter=LateFilter(), page=Page(limit=0))


def test_results_by_group(db, scope) -> None:
    pid = policy(db, scope, measure_without_target=True)
    target(db, scope, pid, 4)
    target(
        db, scope, pid, None, match_kind="priority", match_ref="info", no_target=True
    )
    start(db, scope, ref="ok", facts=ClockFacts(priority="high"))
    start(db, scope, ref="late", facts=ClockFacts(priority="high"))
    start(db, scope, ref="meas", facts=ClockFacts(priority="info"))
    start(db, scope, ref="gone", facts=ClockFacts(priority="info"))
    finish_clock(db, scope=scope, subject=subject("ok"), kind=RES, at=at(1))
    finish_clock(db, scope=scope, subject=subject("late"), kind=RES, at=at(9))
    finish_clock(db, scope=scope, subject=subject("meas"), kind=RES, at=at(2))
    from dotmac_response_obligations import cancel_clock as cancel

    cancel(db, scope=scope, subject=subject("gone"), kind=RES, at=at(2), reason="x")
    period = Period(at(0), at(10))
    (total,) = results(db, scope=scope, period=period)
    assert (total.met, total.breached, total.ended, total.cancelled, total.total) == (
        1,
        1,
        1,
        1,
        4,
    )
    by_priority = {
        r.group: (r.met, r.breached, r.ended)
        for r in results(db, scope=scope, period=period, by="priority")
    }
    assert by_priority == {"high": (1, 1, 0), "info": (0, 0, 1)}
    assert results(db, scope=scope, period=Period(at(5), at(6)))[0].total == 0
    assert (
        results(
            db,
            scope=scope,
            period=Period(at(0), at(10), kind=ObligationKind.QUEUE_WAIT),
        )[0].total
        == 0
    )
    assert [r.group for r in results(db, scope=scope, period=period, by="kind")] == [
        "RESOLUTION"
    ]
    with pytest.raises(ValueError):
        results(db, scope=scope, period=period, by="colour")


def test_clock_select_gives_the_newest_round_for_joining(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 4)
    start(db, scope, ref="a", key="a1")
    finish_clock(db, scope=scope, subject=subject("a"), kind=RES, at=at(1))
    start(db, scope, ref="a", key="a2", started=2)
    start(db, scope, ref="b")
    rows = db.execute(clock_select("ticket")).all()
    assert sorted((r.subject_reference, r.round) for r in rows) == [("a", 2), ("b", 1)]
    assert db.execute(clock_select("other")).all() == []


def test_next_check_is_the_earliest(db, scope) -> None:
    assert next_check(db, scope=scope) is None
    pid = policy(db, scope, warning_seconds=1800)
    target(db, scope, pid, 4)
    start(db, scope, ref="a")
    start(db, scope, ref="b", started=-2)
    assert next_check(db, scope=scope) == at(1.5)  # b's warning


def test_subject_is_required_typed(db, scope) -> None:
    with pytest.raises(TypeError):
        clock_for(db, scope=scope, subject=("ticket", "x"))  # type: ignore[arg-type]
    assert isinstance(S, Subject)
