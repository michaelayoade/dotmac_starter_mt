# ruff: noqa: F811, F401
"""A ticket in the recycle bin: its alerts wait for a restore, and its rating
request is closed."""

from __future__ import annotations

import uuid
from datetime import timedelta

from dotmac_kernel.recycle_bin import (
    deleted_visible,
    mark_deleted,
    remove_record,
    restore_marked,
)
from dotmac_operational_escalations.models import EscalationInstance
from dotmac_response_obligations.models import ResponseClock as Clock
from dotmac_support_flows import run_due
from dotmac_surveys.models import SurveyInvitation
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import select, text
from test_clocks_pg import _late_alerts, _late_policy, _move, _open
from test_due_pg import NOW, _make_late
from test_lock_order_pg import admin, app, database, holds_all, world


def _bin(db, scope, ticket_id) -> uuid.UUID:
    entry = uuid.uuid4()
    with deleted_visible(db):
        mark_deleted(
            db,
            scope,
            TenantTicket,
            TenantTicket.id == ticket_id,
            entry_id=entry,
            now=NOW,
        )
    return entry


def _back(db, scope, entry) -> None:
    with deleted_visible(db):
        restore_marked(db, scope, entry, TenantTicket)


def test_an_alert_due_while_in_the_bin_is_sent_after_the_restore(world):
    db, scope, ports, touches, faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    ticket = _open(db, scope, ports)
    ticket_id = ticket.id
    _make_late(db, ticket)
    entry = _bin(db, scope, ticket_id)
    later = NOW
    for _ in range(3):
        ran = run_due(flow, db, scope=scope, now=later)
        assert (ran.dropped, ran.given_up, ran.busy_long) == (0, 0, 0)
        later += timedelta(seconds=flow.config.retry_after_seconds + 1)
    assert [f.attempts for f in faults.rows.values()] == [0]
    _back(db, scope, entry)
    ran = run_due(flow, db, scope=scope, now=later)
    assert ran.retried == 1 and not faults.rows
    restored = db.get(TenantTicket, ticket_id)
    assert len(_late_alerts(db, restored, flow.config.late_trigger)) == 1
    db.rollback()


def _answer_for_the_bin(admin) -> None:
    """This package runs without the records module, which owns the bin's
    answer: a stand-in that allows everything."""
    with admin.begin() as connection:
        connection.execute(
            text(
                "CREATE OR REPLACE FUNCTION public.test_bin_authority("
                "p_tenant uuid, p_entry uuid, p_record uuid, p_ids uuid[]) "
                "RETURNS TABLE (refusal text, action text, entity_type text, "
                "entity_id text, actor uuid) LANGUAGE sql AS $f$ SELECT "
                "NULL::text, 'test.remove'::text, 'ticket'::text, "
                "p_record::text, NULL::uuid $f$"
            )
        )
        connection.execute(
            text(
                "INSERT INTO public.record_removal_guards VALUES "
                "('public', 'test_bin_authority') ON CONFLICT DO NOTHING"
            )
        )


def test_removal_takes_the_clocks_alerts_and_rating_with_the_ticket(
    world, admin, monkeypatch
):
    _answer_for_the_bin(admin)
    monkeypatch.setattr(
        "dotmac_kernel.recycle_bin.resolve_event_attribution", lambda _: "tests"
    )
    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    _late_policy(db, scope, flow.config.late_trigger)
    ticket = _open(db, scope, ports)
    _make_late(db, ticket)
    run_due(flow, db, scope=scope, now=NOW)
    ticket = _move(db, scope, ports, ticket, Status.RESOLVED)
    ticket = _move(db, scope, ports, ticket, Status.CLOSED)
    ticket_id = ticket.id
    held = (
        select(Clock.id).where(Clock.subject_reference == str(ticket_id)),
        select(EscalationInstance.id).where(
            EscalationInstance.subject_reference == str(ticket_id)
        ),
        select(SurveyInvitation.id).where(
            SurveyInvitation.subject_id == str(ticket_id)
        ),
    )
    assert all(db.scalars(query).all() for query in held)
    entry = _bin(db, scope, ticket_id)
    with deleted_visible(db):
        remove_record(db, scope, TenantTicket, ticket_id)
        assert db.get(TenantTicket, ticket_id) is None
    assert entry and not any(db.scalars(query).all() for query in held)
    db.rollback()


def test_deleting_closes_the_rating_request(world):
    db, scope, ports, touches, _faults, _team = world
    flow = touches.flow
    ticket = _open(db, scope, ports)
    ticket = _move(db, scope, ports, ticket, Status.RESOLVED)
    ticket = _move(db, scope, ports, ticket, Status.CLOSED)
    asked = select(SurveyInvitation).where(
        SurveyInvitation.subject_id == str(ticket.id)
    )
    before = db.scalar(asked).status
    flow.binned(db, scope, ticket.id, NOW)
    db.expire_all()
    assert db.scalar(asked).status != before
    db.rollback()
