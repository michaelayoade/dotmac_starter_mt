# ruff: noqa: F811, F401
"""run_due: late clocks found and told once, failed parts retried, one ticket's
failure never undoing another's, rating requests that ran out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from dotmac_response_obligations.models import ResponseClock
from dotmac_support_flows import due as due_module
from dotmac_support_flows import run_due
from dotmac_surveys.models import SurveyInvitation
from dotmac_ticketing.lifecycle import Status
from sqlalchemy import func, select
from test_clocks_pg import _late_alerts, _late_policy, _move, _open
from test_lock_order_pg import (
    STAFF,
    admin,
    app,
    database,
    holds_all,
    world,
)

NOW = datetime.now(UTC)


def _make_late(db, ticket):
    row = db.scalar(
        select(ResponseClock).where(ResponseClock.subject_reference == str(ticket.id))
    )
    row.started_at = datetime(2001, 1, 1, tzinfo=UTC)
    row.due_at = row.started_at + timedelta(seconds=1)
    row.next_check_at = row.due_at
    db.flush()


def test_a_late_clock_is_found_and_told_once(world):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    first = run_due(flow, db, scope=scope, now=NOW)
    assert first.clocks_late == 1 and first.still_failing == 0
    assert len(_late_alerts(db, t, flow.config.late_trigger)) == 1
    again = run_due(flow, db, scope=scope, now=NOW)
    assert (again.clocks_late, again.clocks_warned, again.retried) == (0, 0, 0)
    assert len(_late_alerts(db, t, flow.config.late_trigger)) == 1
    assert not faults.rows
    db.rollback()


def test_a_failed_alert_is_kept_then_retried_then_gone(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)

    def boom(*a, **k):
        raise RuntimeError("secret detail that must not be stored")

    monkeypatch.setattr(due_module, "run_escalation_part", boom)
    run_due(flow, db, scope=scope, now=NOW)
    assert len(faults.rows) == 1
    (fault,) = faults.rows.values()
    assert fault.kind == "escalation" and fault.attempts == 1
    assert fault.code == "RuntimeError" and "secret" not in repr(fault)
    assert _late_alerts(db, t, flow.config.late_trigger) == []

    # not yet time: nothing is tried
    early = run_due(flow, db, scope=scope, now=NOW)
    assert (early.retried, early.still_failing) == (0, 0)

    # time comes, and it fails again: attempts go up
    later = NOW + timedelta(seconds=flow.config.retry_after_seconds + 1)
    monkeypatch.setattr(due_module, "run_escalation_part", boom)
    second = run_due(flow, db, scope=scope, now=later)
    assert second.still_failing == 1 and second.next_check_at is not None
    assert next(iter(faults.rows.values())).attempts == 2

    # and it works at last
    monkeypatch.undo()
    much_later = later + timedelta(days=1)
    third = run_due(flow, db, scope=scope, now=much_later)
    assert third.retried == 1 and not faults.rows
    assert len(_late_alerts(db, t, flow.config.late_trigger)) == 1
    db.rollback()


def test_one_tickets_failure_does_not_undo_another(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    a, b = _open(db, scope, ports), _open(db, scope, ports)
    _make_late(db, a)
    _make_late(db, b)
    real = due_module.run_escalation_part

    def only_a_fails(db_, scope_, cfg, payload):
        if payload["subject_id"] == str(a.id):
            raise RuntimeError("x")
        return real(db_, scope_, cfg, payload)

    monkeypatch.setattr(due_module, "run_escalation_part", only_a_fails)
    ran = run_due(flow, db, scope=scope, now=NOW)
    assert ran.clocks_late == 2
    assert [f.subject_id for f in faults.rows.values()] == [a.id]
    assert len(_late_alerts(db, b, flow.config.late_trigger)) == 1
    db.rollback()


def test_a_rating_request_that_ran_out_expires(world):
    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    t = _move(db, scope, ports, t, Status.CLOSED)
    invitation = db.scalar(
        select(SurveyInvitation).where(SurveyInvitation.subject_id == str(t.id))
    )
    assert invitation is not None
    invitation.expires_at = datetime(2001, 1, 1, tzinfo=UTC)
    db.flush()
    assert run_due(flow, db, scope=scope, now=NOW).ratings_expired == 1
    assert run_due(flow, db, scope=scope, now=NOW).ratings_expired == 0
    db.rollback()


def test_a_bulk_rerun_is_one_save_per_ticket(world, monkeypatch):
    from dotmac_support_flows import rerun_rules_each

    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    a, b = _open(db, scope, ports), _open(db, scope, ports)
    real = flow.rerun_rules

    def pick(db_, scope_, ticket_id, at):
        if ticket_id == a.id:
            raise RuntimeError("x")
        return real(db_, scope_, ticket_id, at)

    monkeypatch.setattr(flow, "rerun_rules", pick)
    out = rerun_rules_each(flow, db, scope=scope, ticket_ids=[a.id, b.id], at=NOW)
    assert out.failed == ((a.id, "RuntimeError"),)
    assert b.id in out.changed + out.unchanged
    db.rollback()


def _fail_forwarding(monkeypatch, which="escalation"):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(due_module, "run_escalation_part", boom)


def test_a_retry_does_nothing_if_the_ticket_has_moved_on(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    assert len(faults.rows) == 1
    monkeypatch.undo()
    _move(db, scope, ports, t, Status.RESOLVED)  # finished before the retry
    later = NOW + timedelta(days=1)
    ran = run_due(flow, db, scope=scope, now=later)
    assert ran.dropped == 1 and not faults.rows
    assert _late_alerts(db, t, flow.config.late_trigger) == [] or all(
        a.status.value == "CANCELLED"
        for a in _late_alerts(db, t, flow.config.late_trigger)
    )
    db.rollback()


def test_a_rating_retry_for_an_old_close_is_dropped_after_a_reopen(world, monkeypatch):
    import dotmac_support_flows.ticket_flow as tf

    db, scope, ports, touches, faults, _team = world
    flow = touches.flow

    def boom(*a, **k):
        raise RuntimeError("x")

    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    monkeypatch.setattr(tf, "run_rating_part", boom)
    t = _move(db, scope, ports, t, Status.CLOSED)
    assert [f.kind for f in faults.rows.values()] == ["rating"]
    monkeypatch.undo()
    _move(db, scope, ports, t, Status.OPEN)  # reopened before the retry
    ran = run_due(flow, db, scope=scope, now=NOW + timedelta(days=1))
    assert ran.dropped == 1 and not faults.rows
    assert _invitations_for(db, t) == 0
    db.rollback()


def _invitations_for(db, ticket):
    return db.scalar(
        select(func.count()).select_from(SurveyInvitation).where(
            SurveyInvitation.subject_id == str(ticket.id),
            SurveyInvitation.status == "pending",
        )
    )  # fmt: skip


def test_an_alert_is_not_lost_if_the_run_stops_between_tickets(world, monkeypatch):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    a, b = _open(db, scope, ports), _open(db, scope, ports)
    _make_late(db, a)
    _make_late(db, b)
    real = due_module.run_escalation_part
    calls = []

    def die_on_the_second(db_, scope_, cfg, payload):
        calls.append(payload["subject_id"])
        if len(calls) == 2:
            raise SystemExit  # the process goes away mid-run
        return real(db_, scope_, cfg, payload)

    monkeypatch.setattr(due_module, "run_escalation_part", die_on_the_second)
    with pytest.raises(SystemExit):
        run_due(flow, db, scope=scope, now=NOW)
    # the clock was already marked told, but the alert for the second ticket is
    # still on the list, so it is not lost
    assert len(faults.rows) == 1
    monkeypatch.undo()
    run_due(flow, db, scope=scope, now=NOW + timedelta(days=1))
    assert not faults.rows
    assert len(_late_alerts(db, a, flow.config.late_trigger)) == 1
    assert len(_late_alerts(db, b, flow.config.late_trigger)) == 1
    db.rollback()


def test_a_fault_that_keeps_failing_is_given_up_and_reported(world, monkeypatch):
    from dataclasses import replace

    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    flow.config = replace(flow.config, max_fault_attempts=3)
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    now = NOW
    gave = 0
    for _ in range(6):
        gave += run_due(flow, db, scope=scope, now=now).given_up
        now += timedelta(days=1)
    (fault,) = faults.rows.values()
    assert fault.given_up and fault.attempts == 3
    assert gave == 1  # reported once, then left alone
    db.rollback()


def _commit(db, scope):
    from sqlalchemy import text

    db.commit()
    db.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"),
        {"t": str(scope.tenant_id)},
    )
    db.execute(text("SET LOCAL lock_timeout = '3s'"))  # a wait fails, not hangs


def _hold(app, scope, ticket_id):
    """A second session that holds the ticket row, as a bulk change would."""
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    other = Session(app)
    other.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"),
        {"t": str(scope.tenant_id)},
    )
    other.execute(
        text("SELECT 1 FROM mod_tkt.tickets WHERE id = :i FOR UPDATE"),
        {"i": ticket_id},
    )
    return other


def test_a_retry_leaves_a_ticket_someone_else_holds_for_the_next_run(
    world, app, monkeypatch
):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    t = _open(db, scope, ports)
    _make_late(db, t)
    _fail_forwarding(monkeypatch)
    run_due(flow, db, scope=scope, now=NOW)
    monkeypatch.undo()
    attempts = next(iter(faults.rows.values())).attempts
    _commit(db, scope)
    other = _hold(app, scope, t.id)
    later = NOW + timedelta(days=1)
    ran = run_due(flow, db, scope=scope, now=later)  # must not wait on the lock
    assert ran.busy == 1 and ran.retried == 0, [f.code for f in faults.rows.values()]
    assert next(iter(faults.rows.values())).attempts == attempts  # untouched
    other.rollback()
    other.close()
    # the next try was moved on, without a failed attempt being counted
    again = run_due(flow, db, scope=scope, now=later + timedelta(seconds=301))
    assert again.retried == 1 and not faults.rows
    db.rollback()


def test_a_bulk_rerun_skips_tickets_someone_else_holds(world, app):
    from dotmac_support_flows import rerun_rules_each

    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    a, b = _open(db, scope, ports), _open(db, scope, ports)
    _commit(db, scope)
    other = _hold(app, scope, a.id)
    out = rerun_rules_each(flow, db, scope=scope, ticket_ids=[b.id, a.id], at=NOW)
    assert out.busy == (a.id,)
    assert b.id in out.changed + out.unchanged
    other.rollback()
    other.close()
    db.rollback()
