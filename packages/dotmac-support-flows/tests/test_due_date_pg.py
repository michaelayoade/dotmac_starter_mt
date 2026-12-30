# ruff: noqa: F811, F401
"""The response clock owns a ticket's due date, and the status actions go by
ticketing's own command."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel.commands import ALREADY_DONE, DONE, Key
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError
from dotmac_response_obligations.models import ResponseClock, ResponseObservation
from dotmac_support_flows import run_due
from dotmac_ticketing import ports as ticketing_ports_module
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.ports import due_dates, install_ticketing_ports
from dotmac_ticketing.screens import commands
from sqlalchemy import func, select
from test_clocks_pg import _move, _open
from test_lock_order_pg import STAFF, admin, app, database, holds_all, world

NOW = datetime.now(UTC)


@pytest.fixture
def due(world):
    db, scope, ports, touches, faults, _team = world
    wired = replace(ports, due=touches.flow)
    install_ticketing_ports(wired)
    yield db, scope, wired, touches.flow
    ticketing_ports_module.clear_ticketing_ports()


def _clocks(db, ticket):
    return db.scalars(
        select(ResponseClock).where(ResponseClock.subject_reference == str(ticket.id))
    ).all()


def _told(db, clock):
    return db.scalar(
        select(func.count())
        .select_from(ResponseObservation)
        .where(ResponseObservation.clock_id == clock.id)
    )


def test_a_due_date_is_kept_by_the_clock_and_not_in_the_column(due) -> None:
    db, scope, ports, _flow = due
    wanted = NOW + timedelta(days=2)
    ticket = _open(db, scope, ports, due_at=wanted)
    assert ticket.due_at is None
    assert due_dates(db, scope, [ticket.id])[ticket.id] == wanted
    db.rollback()


def test_a_due_date_nothing_would_keep_is_refused(due) -> None:
    db, scope, ports, _flow = due
    with pytest.raises(BadRequestError):
        _open(db, scope, replace(ports, due=None), due_at=NOW + timedelta(days=1))
    db.rollback()


def test_an_old_column_date_gets_one_clock_and_the_past_is_not_sent(due) -> None:
    db, scope, ports, flow = due
    ticket = _open(db, scope, replace(ports, observers=()))
    ticket.due_at = NOW - timedelta(days=3)
    db.flush()
    run_due(flow, db, scope=scope, now=NOW)
    (clock,) = _clocks(db, ticket)
    assert clock.due_at == ticket.due_at and clock.breached_at == ticket.due_at
    assert clock.next_check_at is None
    told = _told(db, clock)
    again = run_due(flow, db, scope=scope, now=NOW)
    assert again.clocks_late == again.clocks_warned == 0
    assert len(_clocks(db, ticket)) == 1 and _told(db, clock) == told
    assert ticket.due_at is not None  # the column stays as history
    db.rollback()


def _ctx(db, scope, can=holds_all):
    return SimpleNamespace(
        db=db,
        tenant_id=scope.tenant_id,
        actor=SimpleNamespace(id=STAFF.party_id),
        can=can,
        now=NOW,
    )


def _run(target, ctx, ticket):
    return commands._move(target)(
        ctx, ticket.id, key=Key("form", "k"), reason="", day=None, values={}
    )


def test_a_status_action_moves_by_the_tickets_own_command(due) -> None:
    db, scope, ports, _flow = due
    ticket = _open(db, scope, ports)
    first = _run(Status.RESOLVED, _ctx(db, scope), ticket)
    assert (first.outcome, first.state) == (DONE, Status.RESOLVED.value)
    again = _run(Status.RESOLVED, _ctx(db, scope), ticket)
    assert again.outcome == ALREADY_DONE
    db.rollback()


def test_a_status_action_asks_the_right(due) -> None:
    db, scope, ports, _flow = due
    ticket = _open(db, scope, ports)
    with pytest.raises(ForbiddenError):
        _run(Status.CANCELLED, _ctx(db, scope, can=lambda code: False), ticket)
    db.rollback()


def test_a_moved_date_moves_the_clock_and_the_past_is_not_sent(due) -> None:
    db, scope, ports, flow = due
    ticket = _open(db, scope, ports)
    past = NOW - timedelta(days=2)
    flow.move_due(db, scope, ticket.id, past, NOW)
    flow.move_due(db, scope, ticket.id, past, NOW)  # once
    (clock,) = _clocks(db, ticket)
    assert clock.due_at == past and clock.breached_at == past
    told = _told(db, clock)
    again = run_due(flow, db, scope=scope, now=NOW)
    assert again.clocks_late == again.clocks_warned == 0
    assert _told(db, clock) == told
    db.rollback()
