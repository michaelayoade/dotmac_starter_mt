"""The clock rework on PostgreSQL: the five faults, the rules, the matching."""

from __future__ import annotations

from datetime import timedelta

from dataclasses import replace

import pytest
from clock_support import FIRST, HOUR, RES, TICKET_STOPS, at, policy, start, subject, target
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockStatus,
    Conflict,
    ImportClock,
    ImportedObservation,
    ImportedPause,
    ObligationKind,
    ObservationKind,
    SavePolicy,
    StartClock,
    apply_stop,
    cancel_clock,
    change_due,
    clock_for,
    clock_history,
    finish_clock,
    import_clock,
    next_check,
    retarget,
    run_due,
    running_seconds,
    save_policy,
    set_stops,
    start_clock,
    start_round,
)
from dotmac_response_obligations.models import (
    ResponseClock,
    ResponseClockPause,
    ResponseObservation,
    ResponseTarget,
)
from sqlalchemy import func, select

S = subject()


def _observations(db, kind=None):
    query = select(ResponseObservation)
    if kind is not None:
        query = query.where(ResponseObservation.kind == kind)
    return db.scalars(query).all()


# ── fault 1: waits are counted when a clock ends ────────────────────────────


def test_finish_counts_the_open_wait(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    paused = apply_stop(db, scope=scope, subject=S, code="waiting_on_customer", at=at(20))
    assert paused.status is ClockStatus.PAUSED
    done = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(30))
    assert done.status is ClockStatus.MET
    assert done.due_at == at(34)  # 24 hours + the 10-hour wait
    assert done.total_paused_seconds == 10 * HOUR
    pause = db.scalar(select(ResponseClockPause))
    assert pause.resumed_at == at(30) and pause.resumed_by_settlement is True


def test_cancel_closes_the_open_wait(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(20))
    gone = cancel_clock(db, scope=scope, subject=S, kind=RES, at=at(30), reason="removed")
    assert gone.status is ClockStatus.CANCELLED and gone.paused_at is None
    assert gone.total_paused_seconds == 10 * HOUR
    assert db.scalar(select(ResponseClockPause)).resumed_by_settlement is True


def test_finishing_twice_gives_the_same_answer(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    start(db, scope)
    first = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(5))
    second = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(9))
    assert first.status is ClockStatus.MET and second == first
    assert cancel_clock(db, scope=scope, subject=S, kind=RES, at=at(9), reason="x") == first
    assert finish_clock(db, scope=scope, subject=subject("nope"), kind=RES, at=at(1)) is None


# ── fault 2: late clocks do not hide new ones ───────────────────────────────


def test_hundred_late_clocks_do_not_hide_a_new_one(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    for number in range(120):
        start(db, scope, ref=f"old-{number}", started=0)
    first = run_due(db, scope=scope, now=at(2), limit=100)
    second = run_due(db, scope=scope, now=at(2), limit=100)
    assert len(first.late) == 100 and len(second.late) == 20
    assert second.next_check_at is None
    start(db, scope, ref="fresh", started=3)
    third = run_due(db, scope=scope, now=at(5), limit=100)
    assert len(third.late) == 1
    fresh = clock_for(db, scope=scope, subject=subject("fresh"))
    assert third.late == (fresh.id,)
    assert len(_observations(db, ObservationKind.BREACH)) == 121


def test_a_late_clock_has_nothing_left_to_check(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    start(db, scope)
    assert next_check(db, scope=scope) == at(1) + timedelta(microseconds=1)
    run_due(db, scope=scope, now=at(2), limit=10)
    assert clock_for(db, scope=scope, subject=S).next_check_at is None
    assert next_check(db, scope=scope) is None


# ── fault 3: late is told once ──────────────────────────────────────────────


def test_late_is_told_once_even_after_a_wait(db, scope, events) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    run_due(db, scope=scope, now=at(25), limit=10)
    apply_stop(db, scope=scope, subject=S, code="waiting_on_customer", at=at(26))
    resumed = apply_stop(db, scope=scope, subject=S, code="open", at=at(30))
    assert resumed.due_at == at(24)  # late stays late: the wait moves nothing
    again = run_due(db, scope=scope, now=at(31), limit=10)
    assert again.late == () and again.warned == ()
    assert len(_observations(db, ObservationKind.BREACH)) == 1
    assert [e.event_type for e in events.events].count(
        "response_obligations.obligation_breached.v1"
    ) == 1


def test_a_wait_before_the_due_time_earns_a_fresh_warning_window(db, scope, events) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS, warning_seconds=HOUR)
    target(db, scope, pid, 24)
    start(db, scope)
    assert run_due(db, scope=scope, now=at(23.5), limit=10).warned
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(23.6))
    apply_stop(db, scope=scope, subject=S, code="open", at=at(33.6))
    clock = clock_for(db, scope=scope, subject=S)
    assert clock.due_at == at(34) and clock.due_revision == 1
    assert run_due(db, scope=scope, now=at(32.9), limit=10).warned == ()
    assert len(run_due(db, scope=scope, now=at(33.5), limit=10).warned) == 1
    assert run_due(db, scope=scope, now=at(33.6), limit=10).warned == ()
    assert len(_observations(db, ObservationKind.WARNING)) == 2


def test_run_due_twice(db, scope) -> None:
    pid = policy(db, scope, warning_seconds=1800)
    target(db, scope, pid, 2)
    start(db, scope)
    a = run_due(db, scope=scope, now=at(1.7), limit=10)
    b = run_due(db, scope=scope, now=at(1.7), limit=10)
    assert len(a.warned) == 1 and b.warned == ()
    c = run_due(db, scope=scope, now=at(3), limit=10)
    d = run_due(db, scope=scope, now=at(3), limit=10)
    assert len(c.late) == 1 and d.late == () and d.escalation_requests == ()
    assert len(_observations(db)) == 2
    assert c.escalation_requests[0].observation is ObservationKind.BREACH
    assert c.escalation_requests[0].round == 1


def test_a_paused_clock_is_not_looked_at(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 2)
    start(db, scope)
    apply_stop(db, scope=scope, subject=S, code="on_hold", at=at(1))
    assert clock_for(db, scope=scope, subject=S).next_check_at is None
    assert run_due(db, scope=scope, now=at(50), limit=10).late == ()


# ── the order of late and wait ──────────────────────────────────────────────


def test_stop_after_due_time_is_late_first(db, scope, events) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    view = apply_stop(db, scope=scope, subject=S, code="waiting_on_customer", at=at(26))
    assert view.status is ClockStatus.PAUSED and view.breached_at == at(24)
    assert len(view.escalations) == 1
    assert view.escalations[0].observation is ObservationKind.BREACH
    done = apply_stop(db, scope=scope, subject=S, code="open", at=at(28))
    assert done.due_at == at(24) and done.breached_at == at(24)
    result = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(29))
    assert result.status is ClockStatus.BREACHED
    assert len(_observations(db, ObservationKind.BREACH)) == 1


def test_a_finish_exactly_on_the_due_time_is_on_time(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    start(db, scope)
    assert finish_clock(db, scope=scope, subject=S, kind=RES, at=at(24)).status is ClockStatus.MET


# ── stop codes ──────────────────────────────────────────────────────────────


def test_reason_overrides_status_stop(db, scope) -> None:
    pid = policy(
        db,
        scope,
        stops={"on_hold": True, "on_hold:site under construction": False, "open": False},
    )
    target(db, scope, pid, 24)
    start(db, scope)
    assert apply_stop(db, scope=scope, subject=S, code="on_hold", at=at(1)).status is ClockStatus.PAUSED
    running = apply_stop(
        db, scope=scope, subject=S, code="On_Hold:Site  Under Construction", at=at(2)
    )
    assert running.status is ClockStatus.RUNNING and running.total_paused_seconds == HOUR
    # And the other way round: a status that runs, one reason under it stops.
    set_stops(db, scope=scope, policy_id=pid, stops={"open": False, "open:waiting for part": True})
    assert apply_stop(db, scope=scope, subject=S, code="open:waiting for part", at=at(3)).status is ClockStatus.PAUSED
    assert apply_stop(db, scope=scope, subject=S, code="open", at=at(4)).status is ClockStatus.RUNNING


def test_stops_can_be_replaced_and_repeated_stops_do_nothing(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    one = apply_stop(db, scope=scope, subject=S, code="pending", at=at(1))
    two = apply_stop(db, scope=scope, subject=S, code="pending", at=at(1))
    assert one == two
    assert db.scalar(select(func.count()).select_from(ResponseClockPause)) == 1
    # Another stopping code switches the reason, the clock keeps waiting.
    three = apply_stop(db, scope=scope, subject=S, code="on_hold", at=at(3))
    assert three.status is ClockStatus.PAUSED
    reasons = db.scalars(select(ResponseClockPause.reason).order_by(ResponseClockPause.paused_at)).all()
    assert reasons == ["pending", "on_hold"]
    set_stops(db, scope=scope, policy_id=pid, stops={"pending": True})
    done = apply_stop(db, scope=scope, subject=S, code="on_hold", at=at(5))
    assert done.status is ClockStatus.RUNNING  # no longer a stop code
    assert apply_stop(db, scope=scope, subject=subject("none"), code="pending", at=at(1)) is None


# ── choosing a target ───────────────────────────────────────────────────────


def _facts(**kw):
    return ClockFacts(**kw)


def test_target_order_each_step(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 100)  # default
    target(db, scope, pid, 90, match_kind="priority", match_ref="High")
    target(db, scope, pid, 80, match_kind="team", match_ref="north")
    target(db, scope, pid, 70, match_kind="category", list_code="lvl2", match_ref="Power")
    target(db, scope, pid, 60, match_kind="subcategory", list_code="lvl2", match_ref="Mains")
    sel = (CategorySelection("lvl2", "power", "mains"),)
    every = _facts(priority="high", team="north", categories=sel, due_at=at(50))

    def hours(ref, facts, **kw):
        view = start(db, scope, ref=ref, facts=facts, **kw)
        return None if view is None else (view.due_at - view.started_at).total_seconds() / HOUR

    # typed first (round 1), then each step falls away in order
    assert hours("a", every, due=50) == 50
    assert hours("b", _facts(priority="high", team="north", categories=sel)) == 60
    assert hours("c", _facts(priority="high", team="north", categories=(CategorySelection("lvl2", "power"),))) == 70
    assert hours("d", _facts(priority="high", team="north")) == 80
    assert hours("e", _facts(priority="HIGH")) == 90
    assert hours("f", _facts(priority="low")) == 100
    assert hours("g", _facts()) == 100
    assert start(db, scope, ref="h", facts=_facts(priority="high")).due_source == "target"


def test_the_order_is_data(db, scope) -> None:
    pid = policy(db, scope, match_order=("priority", "category", "default"))
    target(db, scope, pid, 100)
    target(db, scope, pid, 10, match_kind="priority", match_ref="high")
    target(db, scope, pid, 20, match_kind="category", list_code="type", match_ref="outage")
    facts = _facts(priority="high", categories=(CategorySelection("type", "outage"),))
    view = start(db, scope, facts=facts, due=500)  # typed is not a step here
    assert (view.due_at - view.started_at) == timedelta(hours=10)
    assert view.due_source == "target"


def test_first_response_and_resolution_matched_separately(db, scope) -> None:
    pid = policy(db, scope, first_response_enabled=True)
    target(db, scope, pid, 72, kind=RES)
    target(db, scope, pid, 4, kind=FIRST)
    target(db, scope, pid, 1, kind=FIRST, match_kind="priority", match_ref="urgent")
    facts = _facts(priority="urgent")
    first = start(db, scope, kind=FIRST, facts=facts)
    res = start(db, scope, kind=RES, facts=facts)  # no urgent resolution row: default
    assert (first.due_at - first.started_at) == timedelta(hours=1)
    assert (res.due_at - res.started_at) == timedelta(hours=72)
    assert first.id != res.id
    # One of each can run at once; a second of a kind cannot.
    with pytest.raises(Conflict, match="live clock"):
        start(db, scope, kind=FIRST, key="again")


def test_first_response_is_off_until_the_policy_turns_it_on(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 4, kind=FIRST)
    assert start(db, scope, kind=FIRST) is None
    save_policy(
        db, scope=scope,
        command=SavePolicy("tickets", "Tickets", "ticket", first_response_enabled=True),
        expected_version=1,
    )
    assert start(db, scope, kind=FIRST) is not None


def test_no_target_stops_the_search(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 72)
    target(db, scope, pid, None, match_kind="category", list_code="type", match_ref="Quote", no_target=True)
    target(db, scope, pid, 8, match_kind="priority", match_ref="urgent")
    facts = _facts(priority="urgent", categories=(CategorySelection("type", "quote"),))
    assert start(db, scope, facts=facts) is None  # no clock at all
    assert clock_for(db, scope=scope, subject=S) is None
    other = start(db, scope, ref="T-2", facts=_facts(priority="urgent"))
    assert (other.due_at - other.started_at) == timedelta(hours=8)


def test_no_target_with_measuring_keeps_the_running_time(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS, measure_without_target=True)
    target(db, scope, pid, None, match_kind="category", list_code="type", match_ref="quote", no_target=True)
    facts = _facts(categories=(CategorySelection("type", "quote"),))
    view = start(db, scope, facts=facts)
    assert view.due_at is None and view.next_check_at is None
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(10))
    done = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(30))
    assert done.status is ClockStatus.ENDED and done.breached_at is None
    assert running_seconds(done, at(99)) == 10 * HOUR
    assert run_due(db, scope=scope, now=at(99), limit=5).late == ()


def test_typed_due_wins_first_round_only(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    one = start(db, scope, due=100)
    assert one.due_at == at(100) and one.due_source == "typed"
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(5))
    behind = start_round(db, scope=scope, subject=S, kind=RES, at=at(10), facts=_facts(due_at=at(8)))
    assert behind.due_at == at(34) and behind.due_source == "target"
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(11))
    ahead = start_round(db, scope=scope, subject=S, kind=RES, at=at(20), facts=_facts(due_at=at(90)))
    assert ahead.due_at == at(90) and ahead.due_source == "typed"


def test_new_round_has_full_target_and_old_result_stays(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    first = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(20))
    second = start_round(db, scope=scope, subject=S, kind=RES, at=at(30), facts=_facts())
    assert second.round == 2 and second.due_at == at(54) and second.status is ClockStatus.RUNNING
    repeat = start_round(db, scope=scope, subject=S, kind=RES, at=at(30), facts=_facts())
    assert repeat.id == second.id
    with pytest.raises(Conflict, match="live clock"):
        start_round(db, scope=scope, subject=S, kind=RES, at=at(31), facts=_facts())
    done = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(36))
    assert done.status is ClockStatus.MET and running_seconds(done, at(99)) == 6 * HOUR
    history = clock_history(db, scope=scope, subject=S)
    assert [h.round for h in history] == [1, 2]
    assert history[0].status is ClockStatus.MET and history[0].id == first.id
    assert clock_for(db, scope=scope, subject=S).round == 2
    # a subject that never had a clock gets none, without breaking the save
    assert start_round(db, scope=scope, subject=subject("never"), kind=RES, at=at(1), facts=_facts()) is None


def test_start_after_a_final_clock_is_the_next_round(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    start(db, scope, key="k1")
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(1))
    later = start(db, scope, key="k2", started=5)
    assert later.round == 2


# ── person's due time, retarget ─────────────────────────────────────────────


def test_change_due_puts_late_clock_back(db, scope) -> None:
    """As today for projects: a late clock whose due time is moved ahead runs
    again; the observation it earned stays."""
    pid = policy(db, scope, match_order=("typed",))
    start(db, scope, due=10)
    run_due(db, scope=scope, now=at(12), limit=5)
    assert clock_for(db, scope=scope, subject=S).breached_at == at(10)
    back = change_due(db, scope=scope, subject=S, kind=RES, due_at=at(40), at=at(13), actor_reference="user:1")
    assert back.status is ClockStatus.RUNNING and back.breached_at is None
    assert back.due_source == "changed" and back.due_revision == 1
    assert back.next_check_at == at(40) + timedelta(microseconds=1)
    assert len(_observations(db, ObservationKind.BREACH)) == 1
    again = change_due(db, scope=scope, subject=S, kind=RES, due_at=at(40), at=at(13), actor_reference="user:1")
    assert again == back
    run_due(db, scope=scope, now=at(41), limit=5)
    assert len(_observations(db, ObservationKind.BREACH)) == 2  # a new due time, a new observation
    done = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(42))
    assert done.status is ClockStatus.BREACHED
    assert pid


def test_change_due_to_a_past_time_stays_late_and_leaves_a_settled_clock_alone(db, scope) -> None:
    policy(db, scope, match_order=("typed",))
    start(db, scope, due=10)
    run_due(db, scope=scope, now=at(12), limit=5)
    still = change_due(db, scope=scope, subject=S, kind=RES, due_at=at(11), at=at(13), actor_reference="u")
    assert still.breached_at == at(10) or still.breached_at is not None
    finish_clock(db, scope=scope, subject=S, kind=RES, at=at(14))
    done = change_due(db, scope=scope, subject=S, kind=RES, due_at=at(99), at=at(15), actor_reference="u")
    assert done.due_at == at(11)  # a finished clock comes back unchanged


def test_retarget_keeps_start_and_waits(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    target(db, scope, pid, 48, match_kind="priority", match_ref="low")
    start(db, scope, started=2)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(12))
    apply_stop(db, scope=scope, subject=S, code="open", at=at(22))  # a 10-hour wait
    before = clock_for(db, scope=scope, subject=S)
    assert before.due_at == at(36)
    view = retarget(db, scope=scope, subject=S, kind=RES, facts=_facts(priority="low"), at=at(23))
    assert view.started_at == at(2) and view.due_at == at(2 + 48 + 10)
    assert view.target_seconds == 48 * HOUR and view.due_revision == before.due_revision + 1
    assert view.total_paused_seconds == 10 * HOUR
    same = retarget(db, scope=scope, subject=S, kind=RES, facts=_facts(priority="low"), at=at(24))
    # the marker says when the facts were last kept, so it moves with the call
    assert replace(same, facts_kept_at=view.facts_kept_at) == view


def test_retarget_leaves_a_persons_due_time_alone(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    target(db, scope, pid, 48, match_kind="priority", match_ref="low")
    start(db, scope, due=90)
    kept = retarget(db, scope=scope, subject=S, kind=RES, facts=_facts(priority="low"), at=at(3))
    assert kept.due_at == at(90) and kept.due_source == "typed"


def test_retarget_to_no_target_keeps_measuring(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    target(db, scope, pid, None, match_kind="priority", match_ref="info", no_target=True)
    start(db, scope)
    view = retarget(db, scope=scope, subject=S, kind=RES, facts=_facts(priority="info"), at=at(3))
    assert view.due_at is None and view.next_check_at is None
    assert finish_clock(db, scope=scope, subject=S, kind=RES, at=at(9)).status is ClockStatus.ENDED


def test_retarget_a_late_clock_stays_late(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    target(db, scope, pid, 96, match_kind="priority", match_ref="low")
    start(db, scope)
    run_due(db, scope=scope, now=at(30), limit=5)
    view = retarget(db, scope=scope, subject=S, kind=RES, facts=_facts(priority="low"), at=at(31))
    assert view.breached_at == at(24) and view.next_check_at is None


# ── time ────────────────────────────────────────────────────────────────────


def test_running_seconds_leaves_out_waits(db, scope) -> None:
    pid = policy(db, scope, stops=TICKET_STOPS)
    target(db, scope, pid, 24)
    start(db, scope)
    apply_stop(db, scope=scope, subject=S, code="pending", at=at(4))
    waiting = clock_for(db, scope=scope, subject=S)
    assert running_seconds(waiting, at(10)) == 4 * HOUR  # the open wait is left out
    apply_stop(db, scope=scope, subject=S, code="open", at=at(10))
    assert running_seconds(clock_for(db, scope=scope, subject=S), at(12)) == 6 * HOUR
    done = finish_clock(db, scope=scope, subject=S, kind=RES, at=at(13))
    assert running_seconds(done, at(99)) == 7 * HOUR


# ── one live clock, subject types ───────────────────────────────────────────


def test_one_live_clock_per_subject_and_kind(db, scope) -> None:
    pid = policy(db, scope)
    target(db, scope, pid, 24)
    one = start(db, scope, key="a")
    with pytest.raises(Conflict, match="live clock"):
        start(db, scope, key="b")
    assert start(db, scope, key="a", started=3).id == one.id  # a retry
    with pytest.raises(Conflict, match="reused for different work"):
        start(db, scope, key="a", ref="T-9")
    # The database says the same without the service.
    assert db.scalar(select(func.count()).select_from(ResponseClock)) == 1


def test_same_reference_other_type_is_allowed(db, scope) -> None:
    t = policy(db, scope, code="tickets", subject_type="ticket")
    k = policy(db, scope, code="tasks", subject_type="project_task", match_order=("typed",))
    target(db, scope, t, 24)
    ticket = start(db, scope, code="tickets", ref="42")
    task = start(db, scope, code="tasks", ref="42", due=5)
    assert ticket.subject_type == "ticket" and task.subject_type == "project_task"
    apply_stop(db, scope=scope, subject=subject("42", "ticket"), code="x", at=at(1))
    assert finish_clock(db, scope=scope, subject=subject("42", "ticket"), kind=RES, at=at(2)).status is ClockStatus.MET
    assert clock_for(db, scope=scope, subject=subject("42", "project_task")).status is ClockStatus.RUNNING
    assert k


# ── targets: retire, never edit ─────────────────────────────────────────────


def test_setting_a_target_retires_the_old_one_and_clocks_keep_their_promise(db, scope) -> None:
    pid = policy(db, scope)
    first = target(db, scope, pid, 4)
    clock = start(db, scope)
    assert target(db, scope, pid, 4) == first  # the same promise, the same row
    second = target(db, scope, pid, 1)
    assert second != first
    kept = clock_for(db, scope=scope, subject=S)
    assert kept.due_at == at(4) and kept.target_seconds == 4 * HOUR and kept.target_id == first
    rows = {r.id: r for r in db.scalars(select(ResponseTarget))}
    assert rows[first].active is False and rows[second].active is True
    assert start(db, scope, ref="T-2", started=0).due_at == at(1)
    assert clock.target_id == first


def test_target_input_is_checked(db, scope) -> None:
    pid = policy(db, scope)
    with pytest.raises(Conflict, match="positive"):
        target(db, scope, pid, 0)
    with pytest.raises(Conflict, match="inside the target"):
        target(db, scope, pid, 1, warning_seconds=2 * HOUR)
    with pytest.raises(Conflict, match="needs a list"):
        target(db, scope, pid, 1, match_kind="category", match_ref="x")
    with pytest.raises(Conflict, match="unknown match kind"):
        target(db, scope, pid, 1, match_kind="region", match_ref="x")
    with pytest.raises(Conflict, match="no seconds"):
        target(db, scope, pid, 1, no_target=True, match_kind="team", match_ref="x")


def test_warning_comes_from_the_target_then_the_policy(db, scope) -> None:
    pid = policy(db, scope, warning_seconds=1800)
    target(db, scope, pid, 4, warning_seconds=3600, match_kind="priority", match_ref="high")
    target(db, scope, pid, 4)
    high = start(db, scope, ref="a", facts=_facts(priority="high"))
    other = start(db, scope, ref="b")
    assert high.warn_at == at(3) and other.warn_at == at(3.5)
    assert high.warning_seconds == 3600 and other.warning_seconds == 1800


# ── policies ────────────────────────────────────────────────────────────────


def test_policy_versions_and_checks(db, scope) -> None:
    pid = policy(db, scope)
    same = save_policy(db, scope=scope, command=SavePolicy("tickets", "Tickets", "ticket"), expected_version=None)
    assert same == pid  # a retried create
    with pytest.raises(Conflict, match="already exists"):
        save_policy(db, scope=scope, command=SavePolicy("tickets", "Other", "ticket"), expected_version=None)
    changed = save_policy(
        db, scope=scope,
        command=SavePolicy("tickets", "Tickets", "ticket", measure_without_target=True, retarget_on_change=True),
        expected_version=1,
    )
    assert changed == pid
    with pytest.raises(Conflict, match="changed since"):
        save_policy(db, scope=scope, command=SavePolicy("tickets", "x", "ticket"), expected_version=1)
    with pytest.raises(Conflict, match="unknown match step"):
        save_policy(db, scope=scope, command=SavePolicy("p2", "P", "t", match_order=("typed", "region")), expected_version=None)
    with pytest.raises(Conflict, match="once"):
        save_policy(db, scope=scope, command=SavePolicy("p2", "P", "t", match_order=("typed", "typed")), expected_version=None)
    with pytest.raises(Conflict, match="not found"):
        save_policy(db, scope=scope, command=SavePolicy("p3", "P", "t"), expected_version=4)
    target(db, scope, pid, 1)
    start(db, scope)
    with pytest.raises(Conflict, match="subject type"):
        save_policy(db, scope=scope, command=SavePolicy("tickets", "Tickets", "task", measure_without_target=True, retarget_on_change=True), expected_version=2)


def test_stops_replace_and_delete(db, scope) -> None:
    pid = policy(db, scope, stops={"a": True, "b": False})
    set_stops(db, scope=scope, policy_id=pid, stops={"a": False})
    from dotmac_response_obligations.models import ResponsePolicyStop

    rows = {r.stop_code: r.stops for r in db.scalars(select(ResponsePolicyStop))}
    assert rows == {"a": False}
    with pytest.raises(Conflict, match="twice"):
        set_stops(db, scope=scope, policy_id=pid, stops={"A": True, "a": False})
    with pytest.raises(ValueError):
        set_stops(db, scope=scope, policy_id=pid, stops={"  ": True})


# ── import ──────────────────────────────────────────────────────────────────


def test_import_keeps_everything(db, scope) -> None:
    import uuid

    policy(db, scope, stops=TICKET_STOPS)
    cid = uuid.uuid4()
    command = ImportClock(
        id=cid,
        policy_code="tickets",
        subject_reference="OLD-1",
        kind=RES,
        status=ClockStatus.BREACHED,
        started_at=at(0),
        round=2,
        due_at=at(34),
        warn_at=at(33),
        priority="high",
        target_seconds=24 * HOUR,
        warning_seconds=HOUR,
        due_revision=1,
        settled_at=at(40),
        settlement_reason="closed",
        breached_at=at(34),
        pauses=(
            ImportedPause("pending", at(20), at(30), actor_reference="u:1", note="n", resumed_by_settlement=False),
        ),
        observations=(
            ImportedObservation(ObservationKind.WARNING, at(34), at(33), 1),
            ImportedObservation(ObservationKind.BREACH, at(34), at(35), 1),
        ),
    )
    assert import_clock(db, scope=scope, command=command) == cid
    assert import_clock(db, scope=scope, command=command) == cid  # repeating
    got = clock_for(db, scope=scope, subject=subject("OLD-1"))
    assert (got.id, got.round, got.status, got.due_at, got.settled_at) == (cid, 2, ClockStatus.BREACHED, at(34), at(40))
    assert got.total_paused_seconds == 10 * HOUR and got.due_source == "imported"
    assert got.next_check_at is None
    pause = db.scalar(select(ResponseClockPause))
    assert (pause.reason, pause.paused_at, pause.resumed_at, pause.actor_reference) == ("pending", at(20), at(30), "u:1")
    assert len(_observations(db)) == 2
    # A live imported clock is picked up by the run like any other.
    live = ImportClock(
        id=uuid.uuid4(), policy_code="tickets", subject_reference="OLD-2", kind=RES,
        status=ClockStatus.RUNNING, started_at=at(0), due_at=at(2), due_source="target",
    )
    import_clock(db, scope=scope, command=live)
    assert run_due(db, scope=scope, now=at(3), limit=5).late == (live.id,)
    with pytest.raises(Conflict, match="reused"):
        import_clock(db, scope=scope, command=ImportClock(
            id=cid, policy_code="tickets", subject_reference="OTHER", kind=RES,
            status=ClockStatus.BREACHED, started_at=at(0), due_at=at(1), settled_at=at(2)))
    with pytest.raises(Conflict, match="open wait"):
        import_clock(db, scope=scope, command=ImportClock(
            id=uuid.uuid4(), policy_code="tickets", subject_reference="OLD-3", kind=RES,
            status=ClockStatus.PAUSED, started_at=at(0), due_at=at(1)))


def test_a_late_finish_leaves_the_same_observation_as_the_run(db, scope) -> None:
    """Late figures do not depend on which path noticed it, and never double."""
    pid = policy(db, scope)
    target(db, scope, pid, 1)
    start(db, scope, ref="by-finish")
    start(db, scope, ref="by-run")
    done = finish_clock(db, scope=scope, subject=subject("by-finish"), kind=RES, at=at(3))
    assert done.status is ClockStatus.BREACHED and len(done.escalations) == 1
    run_due(db, scope=scope, now=at(3), limit=10)
    finish_clock(db, scope=scope, subject=subject("by-run"), kind=RES, at=at(4))
    again = finish_clock(db, scope=scope, subject=subject("by-finish"), kind=RES, at=at(9))
    assert again.escalations == ()
    rows = db.scalars(select(ResponseObservation)).all()
    assert len(rows) == 2 and {r.kind for r in rows} == {ObservationKind.BREACH}
    assert {r.due_revision for r in rows} == {0}
