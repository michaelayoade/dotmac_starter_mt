# ruff: noqa: F811, F401, E501, RUF059
"""Review fixes: a late alert belongs to its round, an alert is sent only for a
ticket still open and not held, each outcome line goes to its own decision and
role, one barred helper does not drop the good one, and busy notes."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from dotmac_support_flows import Fault, rerun_rules_each, run_due
from dotmac_support_flows import due as due_module
from dotmac_support_flows import ticket_flow as tf
from dotmac_ticketing import people as ticket_people
from dotmac_ticketing.lifecycle import Status
from dotmac_workforce import PersonRole, RulesOutcome
from dotmac_workforce import assignment as workforce_assignment
from dotmac_workforce import reads as workforce_reads
from dotmac_workforce.assignment import SaveTeam, save_team
from test_chosen_pg import _last, _outcomes, _pend, _row, _rule
from test_clocks_pg import _late_alerts, _late_policy, _move, _open
from test_due_pg import (
    NOW,
    _commit,
    _fail_forwarding,
    _hold,
    _invitations_for,
    _make_late,
)
from test_lock_order_pg import (
    admin,
    app,
    database,
    world,
)


def _boom(*a, **k):
    raise RuntimeError("x")


def _alert_payload(flow, ticket, **more):
    return {
        "subject_id": str(ticket.id),
        "at": NOW.isoformat(),
        "op": "raise",
        "trigger": flow.config.late_trigger,
        "event_key": f"{ticket.id}:k{uuid.uuid4().hex[:6]}",
        "severity": "high",
        "c_kind": "RESOLUTION",
        "c_round": 1,
        **more,
    }


# -- F1: an old round's late alert is not raised on a new round --------------


def test_a_retry_of_an_old_rounds_late_alert_is_dropped_on_a_new_round(
    world, monkeypatch
):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    assert [f.payload["c_round"] for f in faults.rows.values()] == [1]
    monkeypatch.undo()
    t = _move(db, scope, ports, t, Status.RESOLVED)
    _move(db, scope, ports, t, Status.OPEN)  # round 2
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(seconds=301))
    assert ran.dropped == 1 and ran.retried == 0 and not faults.rows
    assert _late_alerts(db, t, flow.config.late_trigger) == []
    db.rollback()


# -- F2: sending goes through the same check as a retry ----------------------


def test_an_alert_is_not_sent_for_a_ticket_resolved_meanwhile(world):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    payload = _alert_payload(flow, t)
    faults.record(
        db,
        scope,
        Fault("escalation", t.id, "note-1", "pending", 0, NOW, payload=payload),
    )
    due_module._send(flow, db, scope, "note-1", t.id, NOW, payload)
    assert _late_alerts(db, t, flow.config.late_trigger) == []
    assert "note-1" not in faults.rows  # nothing to send: the note is struck
    db.rollback()


def test_an_alert_for_a_ticket_another_save_holds_leaves_its_note(world, app):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    payload = _alert_payload(flow, t)
    faults.record(
        db,
        scope,
        Fault("escalation", t.id, "note-2", "pending", 0, NOW, payload=payload),
    )
    _commit(db, scope)
    other = _hold(app, scope, t.id)
    due_module._send(flow, db, scope, "note-2", t.id, NOW, payload)
    assert faults.rows["note-2"].code == "pending"
    assert _late_alerts(db, t, flow.config.late_trigger) == []
    other.rollback()
    other.close()
    db.rollback()


# -- F3: outcome lines go to the decision that made them ---------------------


def _decisions(db, scope, t):
    return workforce_reads.decisions_for(
        db,
        scope=scope,
        subject_type="ticket",
        subject_reference=str(t.id),
        limit=50,
    )


def _each_line_is_its_decisions_own(db, scope, t):
    for d in _decisions(db, scope, t):
        named = {p.person_id for p in d.people}
        for line in d.results:
            assert line.person_id in named


def _naming_each(monkeypatch, who):
    """Each decision names the people ``who()`` gives at that moment; returns
    what each decision named, by decision id."""
    real = workforce_assignment.propose
    named: dict[uuid.UUID, list[uuid.UUID]] = {}

    def propose(db_, *, scope, request, ports):
        out = real(db_, scope=scope, request=request, ports=ports)
        chosen = who()
        named[out.decision_id] = [p for _, p in chosen]
        return RulesOutcome(
            "assigned",
            None,
            tuple(PersonRole(r, p) for r, p in chosen),
            (),
            None,
            out.trace,
            out.decision_id,
        )

    monkeypatch.setattr(tf, "core_propose", propose)
    return named


def _each_decision_has_the_line_of_its_own_person(db, scope, t, named):
    assert len(named) == len(_decisions(db, scope, t))
    for d in _decisions(db, scope, t):
        assert [o.person_id for o in d.results] == named[d.id]
        assert [o.code for o in d.results] == ["assigned"] * len(named[d.id])


def test_decisions_at_the_same_instant_each_get_their_own_lines(world, monkeypatch):
    db, scope, ports, touches, _faults, _team = world
    people = iter(uuid.uuid4() for _ in range(10))
    named = _naming_each(monkeypatch, lambda: [("assignee", next(people))])
    t = _open(db, scope, ports)
    at = _decisions(db, scope, t)[0].at
    for _ in range(5):
        touches.flow.rerun_rules(db, scope, t.id, at)
    assert len(_decisions(db, scope, t)) == 6
    _each_decision_has_the_line_of_its_own_person(db, scope, t, named)
    db.rollback()


def test_a_rerun_with_an_earlier_time_keeps_its_line_on_its_own_decision(
    world, monkeypatch
):
    db, scope, ports, touches, _faults, _team = world
    people = iter(uuid.uuid4() for _ in range(10))
    named = _naming_each(monkeypatch, lambda: [("assignee", next(people))])
    t = _open(db, scope, ports)
    early = datetime(2001, 1, 1, tzinfo=UTC)
    for _ in range(3):
        touches.flow.rerun_rules(db, scope, t.id, early)  # must not conflict
    assert len(_decisions(db, scope, t)) == 4
    _each_decision_has_the_line_of_its_own_person(db, scope, t, named)
    db.rollback()


def _naming(monkeypatch, *people):
    real = workforce_assignment.propose

    def propose(db_, *, scope, request, ports):
        out = real(db_, scope=scope, request=request, ports=ports)
        return RulesOutcome(
            "assigned",
            None,
            tuple(PersonRole(r, p) for r, p in people),
            (),
            None,
            out.trace,
            out.decision_id,
        )

    monkeypatch.setattr(tf, "core_propose", propose)


def test_one_person_in_two_roles_with_different_results_is_two_lines(
    world, monkeypatch
):
    db, scope, ports, touches, _faults, _team = world
    x = uuid.uuid4()
    _naming(monkeypatch, ("assignee", x), ("helper", x))

    def not_assignable(*a, **k):
        raise tf.TicketNotAssignable("no")

    monkeypatch.setattr(tf, "core_set_roles", not_assignable)
    t = _open(db, scope, ports)  # opening must not fail
    assert _row(db, t).assigned_to_id == x
    assert sorted(_outcomes(db, scope, t), key=str) == sorted(
        [(x, "assigned"), (x, "skipped_not_assignable")], key=str
    )
    db.rollback()


# -- F4: one barred helper does not drop the good one ------------------------


def test_a_barred_helper_does_not_drop_the_good_one(world, monkeypatch):
    db, scope, ports, touches, _faults, _team = world
    barred, good = uuid.uuid4(), uuid.uuid4()
    _naming(monkeypatch, ("helper", barred), ("helper", good))
    real = ports.people.can_be_assigned
    monkeypatch.setattr(
        type(ports.people),
        "can_be_assigned",
        lambda self, db_, scope_, check: (
            check.person_id != barred and real(db_, scope_, check)
        ),
    )
    t = _open(db, scope, ports)
    held = {
        r.person_id
        for r in ticket_people.people_on(db, scope=scope, ticket_ids=[t.id])[t.id]
    }
    assert good in held and barred not in held
    assert sorted(_outcomes(db, scope, t), key=str) == sorted(
        [(barred, "skipped_not_assignable"), (good, "assigned")], key=str
    )
    db.rollback()


# -- busy notes ---------------------------------------------------------------


def _one_failed_late_ticket(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    monkeypatch.undo()
    return t


def test_a_held_ticket_moves_the_next_try_on_and_keeps_busy_since(
    world, app, monkeypatch
):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    flow.config = replace(flow.config, busy_report_after_seconds=600)
    t = _one_failed_late_ticket(world, monkeypatch)
    attempts = next(iter(faults.rows.values())).attempts
    _commit(db, scope)
    other = _hold(app, scope, t.id)
    first_time = NOW + timedelta(days=1)
    ran = run_due(flow, db, scope=scope, now=first_time)
    note = next(iter(faults.rows.values()))
    assert (ran.busy, ran.busy_long) == (1, 0)
    assert note.attempts == attempts and note.busy_since == first_time
    assert note.next_try_at == first_time + timedelta(seconds=300)
    assert ran.next_check_at is not None and ran.next_check_at <= note.next_try_at
    later = first_time + timedelta(seconds=700)
    ran = run_due(flow, db, scope=scope, now=later)
    note = next(iter(faults.rows.values()))
    assert (ran.busy, ran.busy_long) == (1, 1)  # held past the setting: reported
    assert note.busy_since == first_time and note.attempts == attempts
    other.rollback()
    other.close()
    db.rollback()


def test_a_retry_for_a_ticket_that_does_not_exist_is_given_up(world):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    gone = uuid.uuid4()
    faults.record(
        db,
        scope,
        Fault(
            "escalation", gone, "ghost", "RuntimeError", 1, NOW,
            payload={
                "subject_id": str(gone), "at": NOW.isoformat(), "op": "raise",
                "trigger": flow.config.late_trigger, "event_key": "k",
                "severity": "high", "c_kind": "RESOLUTION", "c_round": 1,
            },
        ),
    )  # fmt: skip
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(seconds=1))
    assert ran.dropped == 1 and ran.busy == 0 and not faults.rows
    db.rollback()


def test_a_bulk_rerun_lists_ids_that_are_no_ticket_apart(world):
    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    a = _open(db, scope, ports)
    ghost = uuid.uuid4()
    out = rerun_rules_each(flow, db, scope=scope, ticket_ids=[ghost, a.id], at=NOW)
    assert out.missing == (ghost,) and out.busy == ()
    assert a.id in out.changed + out.unchanged
    db.rollback()


def test_held_tickets_do_not_block_a_free_ticket_behind_them(world, app, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    tickets = [_open(db, scope, ports) for _ in range(3)]
    for t in tickets:
        _make_late(db, t)
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    monkeypatch.undo()
    order = [f.subject_id for f in faults.rows.values()]
    assert len(order) == 3
    _commit(db, scope)
    held = [_hold(app, scope, order[0]), _hold(app, scope, order[1])]
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(days=1), limit=2)
    assert ran.busy == 2 and ran.retried == 1
    assert order[2] not in [f.subject_id for f in faults.rows.values()]
    for other in held:
        other.rollback()
        other.close()
    db.rollback()


def test_a_first_failure_is_counted_and_asks_for_a_wake(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    ran = run_due(flow, db, scope=scope, now=NOW)
    assert ran.still_failing == 1
    soon = NOW + timedelta(seconds=flow.config.retry_after_seconds)
    assert ran.next_check_at is not None and ran.next_check_at <= soon
    assert flow.ports.wake.calls[-1][1] == ran.next_check_at
    db.rollback()


# -- a failed created alert is retried while the ticket is unfinished --------


def test_a_failed_created_alert_is_retried_after_a_status_change(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    monkeypatch.setattr(tf, "run_escalation_part", _boom)
    t = _open(db, scope, ports)
    assert any(f.payload.get("c_status") for f in faults.rows.values())
    monkeypatch.undo()
    _move(db, scope, ports, t, Status.PENDING)  # a different status by now
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(days=1))
    assert ran.retried >= 1
    assert len(_late_alerts(db, t, flow.config.created_trigger)) == 1
    db.rollback()


# -- a failed withdraw: older requests are withdrawn before asking again -----


def test_a_failed_withdraw_is_made_good_when_the_next_request_is_asked(
    world, monkeypatch
):
    db, scope, ports, touches, faults, _team = world
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    t = _move(db, scope, ports, t, Status.CLOSED)
    assert _invitations_for(db, t) == 1
    monkeypatch.setattr(tf, "run_rating_part", _boom)
    t = _move(db, scope, ports, t, Status.OPEN)  # the withdraw fails
    monkeypatch.undo()
    assert _invitations_for(db, t) == 1
    t = _move(db, scope, ports, t, Status.RESOLVED)
    t = _move(db, scope, ports, t, Status.CLOSED)
    assert _invitations_for(db, t) == 1  # the old one was withdrawn, one is asked
    db.rollback()


# -- a team the ticket does not take gets its own line -----------------------


def _team_lines(db, scope, t):
    return [(o.team_id, o.code) for o in _last(db, scope, t).results if o.team_id]


def test_a_team_the_application_refuses_gets_a_team_refused_line(world, monkeypatch):
    db, scope, ports, touches, _faults, north = world
    south = save_team(db, scope=scope, command=SaveTeam("south-r", "South"), key="sr")
    _rule(db, scope, "to south", strategy="team_only", team_id=south)
    t = _open(db, scope, ports)
    real = ports.people.can_team_be_assigned
    monkeypatch.setattr(
        type(ports.people),
        "can_team_be_assigned",
        lambda self, db_, scope_, check: (
            check.team_id != south and real(db_, scope_, check)
        ),
    )
    _pend(db, scope, ports, t)  # the save goes through
    assert _row(db, t).assigned_team_id != south
    assert _team_lines(db, scope, t) == [(south, "team_refused")]
    db.rollback()


def test_a_team_a_person_chose_gets_a_team_kept_chosen_line(world, monkeypatch):
    db, scope, ports, touches, _faults, north = world
    south = save_team(db, scope=scope, command=SaveTeam("south-k", "South"), key="sk")
    mine = save_team(db, scope=scope, command=SaveTeam("mine-k", "Mine"), key="mk")
    t = _open(db, scope, ports, assigned_team_id=mine)
    assert _row(db, t).team_source == "chosen"
    real = workforce_assignment.propose

    def pushy(db_, *, scope, request, ports):
        out = real(db_, scope=scope, request=request, ports=ports)
        return RulesOutcome(
            "assigned", south, (), (), None, out.trace, out.decision_id
        )

    monkeypatch.setattr(tf, "core_propose", pushy)
    _pend(db, scope, ports, t)
    assert _row(db, t).assigned_team_id == mine
    assert _team_lines(db, scope, t) == [(south, "team_kept_chosen")]
    db.rollback()


# -- the wake includes the earliest note that is still waiting ----------------


def test_a_pass_with_nothing_due_still_wakes_for_the_waiting_note(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    t = _one_failed_late_ticket(world, monkeypatch)
    (note,) = faults.rows.values()
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(seconds=1))  # not yet
    assert ran.retried == 0 and ran.next_check_at == note.next_try_at
    assert flow.ports.wake.calls[-1][1] == note.next_try_at
    db.rollback()


def test_the_wake_after_a_limit_covers_the_notes_left_over(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    for _ in range(3):
        _make_late(db, _open(db, scope, ports))
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    monkeypatch.undo()
    later = NOW + timedelta(days=1)
    ran = run_due(flow, db, scope=scope, now=later, limit=1)
    assert ran.retried == 1 and len(faults.rows) == 2
    # the two left are due already: the wake is not later than now
    assert ran.next_check_at is not None and ran.next_check_at <= later
    db.rollback()


def test_a_save_wakes_for_the_waiting_note_too(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    monkeypatch.setattr(tf, "run_escalation_part", _boom)
    _open(db, scope, ports)
    (note,) = (f for f in faults.rows.values())
    assert touches.flow.ports.wake.calls[-1][1] == note.next_try_at
    db.rollback()
