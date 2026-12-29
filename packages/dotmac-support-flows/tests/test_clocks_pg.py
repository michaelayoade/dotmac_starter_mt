# ruff: noqa: F811, F401, E501, RUF059
"""Clocks by status and category, and one rating per close, through real saves."""

from __future__ import annotations

from dotmac_ticketing.contracts import MoveRefused
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_response_obligations import ObligationKind, Subject
from dotmac_response_obligations.service import clock_for, set_stops
from dotmac_surveys.models import SurveyInvitation
from dotmac_ticketing import actions, categories
from dotmac_ticketing.contracts import CreateTicket, MoveVerdict, SaveCategory
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_ticketing.ports import install_ticketing_ports
from sqlalchemy import func, select
from test_lock_order_pg import (
    STAFF,
    admin,
    app,
    database,
    holds_all,
    world,
)


def _open(db, scope, ports, **fields):
    return actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM, **fields),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def _move(db, scope, ports, ticket, target):
    reason = {
        Status.PENDING: "awaiting_third_party",
        Status.WAITING_ON_CUSTOMER: "awaiting_customer_reply",
        Status.CANCELLED: "duplicate",
    }.get(target)
    return actions.move_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=ticket.id,
        expected_version=ticket.version, target=target, reason=reason, ports=ports,
    )  # fmt: skip


def _clock(db, scope, ticket, kind=ObligationKind.RESOLUTION):
    return clock_for(
        db, scope=scope, subject=Subject("ticket", str(ticket.id)), kind=kind
    )


def _invitations(db, ticket):
    return db.scalar(
        select(func.count()).select_from(SurveyInvitation).where(
            SurveyInvitation.recipient_ref == "customer-1"
        )
    )  # fmt: skip


def test_waiting_statuses_pause_and_work_statuses_resume(world):
    db, scope, ports, touches, _faults, _team = world
    set_stops(
        db,
        scope=scope,
        policy_id=touches.policy_id,
        stops={"waiting_on_customer": True},
    )
    t = _open(db, scope, ports)
    assert _clock(db, scope, t).status.value == "RUNNING"
    t = _move(db, scope, ports, t, Status.WAITING_ON_CUSTOMER)
    assert _clock(db, scope, t).status.value == "PAUSED"
    t = _move(db, scope, ports, t, Status.OPEN)
    assert _clock(db, scope, t).status.value == "RUNNING"
    t = _move(db, scope, ports, t, Status.PENDING)  # a status that does not stop it
    assert _clock(db, scope, t).status.value == "RUNNING"


def test_finishing_cancelling_and_reopening_follow_the_status(world):
    db, scope, ports, touches, _faults, _team = world
    a = _open(db, scope, ports)
    a = _move(db, scope, ports, a, Status.RESOLVED)
    assert _clock(db, scope, a).status.value in ("MET", "ENDED")
    a = _move(db, scope, ports, a, Status.OPEN)  # reopened: a new round
    assert (
        _clock(db, scope, a).round == 2
        and _clock(db, scope, a).status.value == "RUNNING"
    )
    b = _open(db, scope, ports)
    b = _move(db, scope, ports, b, Status.CANCELLED)
    assert _clock(db, scope, b).status.value == "CANCELLED"


def test_a_category_sets_the_hours_and_a_change_of_category_retargets(world):
    db, scope, ports, touches, _faults, _team = world
    ports = replace(ports, categories=touches.flow)
    install_ticketing_ports(ports)
    for code, hours in (("fibre", 2), ("wireless", 8)):
        categories.save_category(
            db, scope=scope, actor=STAFF, holds=holds_all,
            category=SaveCategory(code, code.title(), resolution_hours=hours),
            ports=ports,
        )  # fmt: skip
    t = _open(db, scope, ports, category_code="fibre")
    clock = _clock(db, scope, t)
    assert clock.target_seconds == 2 * 3600
    from dotmac_ticketing.contracts import TicketEdit

    actions.edit_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, edit=TicketEdit(category_code="wireless"), ports=ports,
    )  # fmt: skip
    assert _clock(db, scope, t).target_seconds == 8 * 3600
    db.rollback()


def test_a_second_level_category_has_its_own_hours(world):
    db, scope, ports, touches, _faults, _team = world
    ports = replace(ports, categories=touches.flow)
    install_ticketing_ports(ports)
    categories.save_category(
        db, scope=scope, actor=STAFF, holds=holds_all,
        category=SaveCategory("net", "Net", resolution_hours=10), ports=ports,
    )  # fmt: skip
    categories.save_category(
        db, scope=scope, actor=STAFF, holds=holds_all,
        category=SaveCategory("down", "Down", parent_code="net", resolution_hours=1), ports=ports,
    )  # fmt: skip
    t = _open(db, scope, ports, category_code="down")
    assert _clock(db, scope, t).target_seconds == 3600
    u = _open(db, scope, ports, category_code="net")
    assert _clock(db, scope, u).target_seconds == 10 * 3600
    db.rollback()


def test_one_rating_per_close_and_a_reopened_ticket_gets_a_second(world):
    db, scope, ports, touches, _faults, _team = world
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    assert _invitations(db, t) == 0  # not asked before the close
    t = _move(db, scope, ports, t, Status.CLOSED)
    assert _invitations(db, t) == 1
    t = _move(db, scope, ports, t, Status.OPEN)  # reopened: the question is withdrawn
    t = _move(db, scope, ports, t, Status.RESOLVED)
    t = _move(db, scope, ports, t, Status.CLOSED)
    # a second close is a second round: one more invitation, never two for one close
    assert _invitations(db, t) == 2


class _Refuse:
    def may_move(self, db, scope, request):
        return MoveVerdict(False, "work order still open")


def test_a_refused_close_stops_no_clock_and_sends_no_rating(world):
    db, scope, ports, touches, _faults, _team = world
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    refusing = replace(ports, guard=_Refuse())
    install_ticketing_ports(refusing)
    before = _invitations(db, t)
    with pytest.raises(MoveRefused, match="work order"):
        _move(db, scope, refusing, t, Status.CLOSED)
    assert _invitations(db, t) == before
    assert _clock(db, scope, t).status.value in (
        "MET",
        "ENDED",
    )  # resolved earlier, untouched
    db.rollback()


def test_a_guard_that_refuses_a_customer_answer_or_the_timer_changes_nothing(world):
    from datetime import UTC, datetime

    from dotmac_ticketing import confirmation
    from dotmac_ticketing import settings as tsettings
    from dotmac_ticketing.contracts import RequesterProof, TicketActor

    db, scope, ports, touches, _faults, _team = world
    tsettings.ensure_defaults(db, scope=scope)
    tsettings.save_settings(
        db, scope=scope, actor=STAFF, holds=holds_all,
        settings=replace(
            tsettings.read_settings(db, scope=scope),
            confirmation_enabled=True, confirmation_hours=1,
        ),
        expected_version=1,
    )  # fmt: skip
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.RESOLVED)
    confirmation.ask_confirmation(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, key=uuid.uuid4().hex, ports=ports,
    )  # fmt: skip
    refusing = replace(ports, guard=_Refuse())
    install_ticketing_ports(refusing)
    customer = TicketActor("customer", party_id=uuid.uuid4())
    db.refresh(t)
    before = (
        _invitations(db, t),
        _clock(db, scope, t).status,
        _clock(db, scope, t).round,
    )
    with pytest.raises(confirmation.ConfirmationBlocked):
        confirmation.confirm(
            db, scope=scope, actor=customer, holds=lambda _: False, ticket_id=t.id,
            expected_version=t.version, via="customer",
            proof=RequesterProof(t.id, customer), ports=refusing,
        )  # fmt: skip
    run = confirmation.settle_due(
        db, scope=scope, now=datetime.now(UTC) + timedelta(days=3), ports=refusing
    )
    assert (run.settled, run.blocked) == (0, 1)
    after = (
        _invitations(db, t),
        _clock(db, scope, t).status,
        _clock(db, scope, t).round,
    )
    assert after == before  # no rating asked, no clock moved
    db.rollback()


def _late_policy(db, scope, trigger):
    from dotmac_operational_escalations import DraftPolicyVersion
    from dotmac_operational_escalations import SavePolicy as EscSavePolicy
    from dotmac_operational_escalations.service import (
        activate_policy_version,
        draft_policy_version,
    )
    from dotmac_operational_escalations.service import save_policy as save_esc
    from test_lock_order_pg import NOW

    pid = save_esc(
        db, scope=scope,
        command=EscSavePolicy("late", "late", "ticket", trigger),
        expected_version=None,
    )  # fmt: skip
    version = draft_policy_version(
        db, scope=scope, command=DraftPolicyVersion(pid, 1, ("EMAIL",))
    )
    activate_policy_version(db, scope=scope, version_id=version.id, at=NOW)


def _late_alerts(db, ticket, trigger):
    from dotmac_operational_escalations.models import EscalationInstance

    return list(
        db.scalars(
            select(EscalationInstance).where(
                EscalationInstance.subject_reference == str(ticket.id),
                EscalationInstance.trigger == trigger,
            )
        )
    )


def test_finishing_a_clock_nobody_noticed_was_late_raises_the_late_alert(world):
    from dotmac_response_obligations.models import ResponseClock

    db, scope, ports, touches, _faults, _team = world
    _late_policy(db, scope, touches.flow.config.late_trigger)
    t = _open(db, scope, ports)
    row = db.scalar(
        select(ResponseClock).where(ResponseClock.subject_reference == str(t.id))
    )
    row.started_at = datetime(2001, 1, 1, tzinfo=UTC)
    row.due_at = row.started_at + timedelta(seconds=1)  # long past, never swept
    row.next_check_at = row.due_at
    db.flush()
    _move(db, scope, ports, t, Status.RESOLVED)
    assert _clock(db, scope, t).status.value == "BREACHED"
    alerts = _late_alerts(db, t, touches.flow.config.late_trigger)
    assert len(alerts) == 1  # told; a finished ticket keeps nothing open (below)
    db.rollback()


def test_a_merged_ticket_ends_its_clock_and_the_survivor_keeps_its_own(world):
    from dotmac_operational_escalations.models import EscalationInstance
    from dotmac_ticketing import relations

    db, scope, ports, touches, _faults, _team = world
    source, target = _open(db, scope, ports), _open(db, scope, ports)
    before = _clock(db, scope, target)
    relations.merge(
        db, scope=scope, actor=STAFF, holds=holds_all, ports=ports,
        ticket_id=source.id, expected_version=source.version,
        into_id=target.id, into_version=target.version, reason=None,
    )  # fmt: skip
    assert _clock(db, scope, source).status.value == "CANCELLED"
    after = _clock(db, scope, target)
    assert after.status.value == "RUNNING" and after.due_at == before.due_at
    assert _invitations(db, source) == 0
    live = db.scalars(
        select(EscalationInstance).where(
            EscalationInstance.subject_reference == str(source.id),
            EscalationInstance.status.in_(("OPEN", "ACKNOWLEDGED")),
        )
    ).all()
    assert live == []  # nothing left open for the ticket that went away
    mine = db.scalars(
        select(EscalationInstance).where(
            EscalationInstance.subject_reference == str(target.id)
        )
    ).all()
    assert len({m.dedup_key for m in mine}) == len(mine)  # no doubles
    db.rollback()


def test_a_ticket_reopened_from_cancelled_gets_a_new_round(world):
    db, scope, ports, _t, _f, _team = world
    t = _open(db, scope, ports)
    t = _move(db, scope, ports, t, Status.CANCELLED)
    assert _clock(db, scope, t).status.value == "CANCELLED"
    t = _move(db, scope, ports, t, Status.OPEN)
    clock = _clock(db, scope, t)
    assert clock.round == 2 and clock.status.value == "RUNNING"
    db.rollback()


def test_a_ticket_finished_late_leaves_no_alert_open(world):
    from dotmac_operational_escalations.models import EscalationInstance
    from dotmac_response_obligations.models import ResponseClock

    db, scope, ports, touches, _faults, _team = world
    _late_policy(db, scope, touches.flow.config.late_trigger)
    t = _open(db, scope, ports)
    row = db.scalar(
        select(ResponseClock).where(ResponseClock.subject_reference == str(t.id))
    )
    row.started_at = datetime(2001, 1, 1, tzinfo=UTC)
    row.due_at = row.started_at + timedelta(seconds=1)
    db.flush()
    _move(db, scope, ports, t, Status.RESOLVED)
    alerts = _late_alerts(db, t, touches.flow.config.late_trigger)
    assert len(alerts) == 1  # it was told, so the lateness is on record
    live = db.scalars(
        select(EscalationInstance).where(
            EscalationInstance.subject_reference == str(t.id),
            EscalationInstance.status.in_(("OPEN", "ACKNOWLEDGED")),
        )
    ).all()
    assert live == []  # and nothing is left open for a finished ticket
    db.rollback()
