"""The measured moments of a ticket, written as they happen.

Who is on a line is the member of staff who did it then; the customer, a timer or
a rule is nobody.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.command_guard import under_a_rule
from dotmac_kernel.settings_resolver import (
    SettingDomain,
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.hours import working_hours
from dotmac_ticketing.lifecycle import LifecycleClass, Status
from dotmac_ticketing.models import TenantTicket, TenantTicketChange, TicketFact

FIRST_ANSWER = "first_answer"
SOLVED = "solved"
REOPENED = "reopened"
HANDED_ON = "handed_on"
#: Beside SOLVED: the same moment counted for who had the ticket then.
SOLVED_HELD = "solved_held"
#: Its answer: opened again soon enough that it was not solved. ``at`` is the
#: moment of the solving, so a period takes both or neither.
UNSOLVED = "unsolved"
#: Resolved or closed by a timer or a rule, with nobody pressing.
BY_ITSELF = "by_itself"

REOPEN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("ticketing"),
    key="reopened_unsolved_days",
    value_type=SettingValueType.integer,
    default=7,
    label="Days in which opening again means it was not solved",
    min_value=0,
)
register_specs([REOPEN_DAYS])
_RUNNING = (LifecycleClass.OPEN, LifecycleClass.WAITING)
_ENDED = (LifecycleClass.RESOLVED, LifecycleClass.CLOSED)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _doer(actor: TicketActor) -> UUID | None:
    return actor.party_id if actor.kind == "staff" and not under_a_rule() else None


def _hours(db: Session, tenant_id: UUID, since: datetime, until: datetime) -> float:
    return working_hours(db, tenant_id, _aware(since), _aware(until))


def _write(
    db: Session,
    ticket: TenantTicket,
    fact: str,
    at: datetime,
    person: UUID | None,
    team: UUID | None,
    hours: float | None = None,
    waiting: float | None = None,
) -> None:
    db.add(
        TicketFact(
            tenant_id=ticket.tenant_id,
            ticket_id=ticket.id,
            fact=fact,
            at=at,
            person_id=person,
            team_id=team,
            hours=None if hours is None else Decimal(str(round(hours, 2))),
            waiting_hours=None if waiting is None else Decimal(str(round(waiting, 2))),
        )
    )


def answered(
    db: Session, ticket: TenantTicket, actor: TicketActor, at: datetime
) -> None:
    """The first reply a member of staff wrote where the requester reads it."""
    if _doer(actor) is None:
        return
    before = db.scalar(
        select(TicketFact.id)
        .where(
            TicketFact.tenant_id == ticket.tenant_id,
            TicketFact.ticket_id == ticket.id,
            TicketFact.fact == FIRST_ANSWER,
        )
        .limit(1)
    )
    if before is None:
        opened = ticket.opened_at or ticket.created_at
        hours = _hours(db, ticket.tenant_id, opened, at)
        _write(
            db,
            ticket,
            FIRST_ANSWER,
            at,
            actor.party_id,
            ticket.assigned_team_id,
            hours,
        )


def _round(db: Session, ticket: TenantTicket, at: datetime) -> tuple[float, float]:
    """Working hours of this round, ``(with us, with the customer)``. A round
    starts at the opening or the last reopening."""
    since = db.scalar(
        select(TicketFact.at)
        .where(
            TicketFact.tenant_id == ticket.tenant_id,
            TicketFact.ticket_id == ticket.id,
            TicketFact.fact == REOPENED,
        )
        .order_by(TicketFact.at.desc())
        .limit(1)
    )
    since = _aware(since or ticket.opened_at or ticket.created_at)
    moves = db.execute(
        select(TenantTicketChange.new_value, TenantTicketChange.effective_at)
        .where(
            TenantTicketChange.tenant_id == ticket.tenant_id,
            TenantTicketChange.ticket_id == ticket.id,
            TenantTicketChange.field == "status",
        )
        .order_by(TenantTicketChange.effective_at)
    ).all()
    waiting, asked = 0.0, None
    for status, moved in moves:
        moved = max(_aware(moved), since)
        if asked is not None:
            waiting += _hours(db, ticket.tenant_id, asked, moved)
            asked = None
        if status == Status.WAITING_ON_CUSTOMER.value:
            asked = moved
    if asked is not None:
        waiting += _hours(db, ticket.tenant_id, asked, at)
    total = _hours(db, ticket.tenant_id, since, at)
    return max(total - waiting, 0.0), waiting


def moved(
    db: Session,
    ticket: TenantTicket,
    target: Status,
    actor: TicketActor,
    at: datetime,
) -> None:
    """Called before the move is saved: ``ticket`` still has its old status."""
    if target is Status.MERGED:
        return  # nothing was solved: the work goes on in the other ticket
    old = Status(ticket.status).lifecycle_class
    new = target.lifecycle_class
    nobody = actor.kind in ("system", "rule") or under_a_rule()
    if nobody and new in _ENDED and target.value != ticket.status:
        _write(db, ticket, BY_ITSELF, at, None, ticket.assigned_team_id)
    if old in _RUNNING and new in _ENDED:
        ours, theirs = _round(db, ticket, at)
        _write(
            db,
            ticket,
            SOLVED,
            at,
            _doer(actor),
            ticket.assigned_team_id,
            ours,
            theirs,
        )
        _write(
            db,
            ticket,
            SOLVED_HELD,
            at,
            ticket.assigned_to_id,
            ticket.assigned_team_id,
        )
    elif old in _ENDED and new in _RUNNING:
        _write(db, ticket, REOPENED, at, _doer(actor), ticket.assigned_team_id)
        _unsolved(db, ticket, at)


def _unsolved(db: Session, ticket: TenantTicket, reopened: datetime) -> None:
    """Judged as it is opened again, by the days set then."""
    held = db.scalar(
        select(TicketFact)
        .where(
            TicketFact.tenant_id == ticket.tenant_id,
            TicketFact.ticket_id == ticket.id,
            TicketFact.fact == SOLVED_HELD,
        )
        .order_by(TicketFact.at.desc())
        .limit(1)
    )
    if held is None:
        return
    days = resolve(db, REOPEN_DAYS, tenant_id=ticket.tenant_id)
    if _aware(reopened) - _aware(held.at) <= timedelta(days=days):
        _write(db, ticket, UNSOLVED, held.at, held.person_id, held.team_id)


def handed_on(db: Session, ticket: TenantTicket, to: UUID | None, at: datetime) -> None:
    """It left one person for another or for nobody: counted for who had it.
    Called before the assignment is saved."""
    if ticket.assigned_to_id is not None and ticket.assigned_to_id != to:
        _write(
            db,
            ticket,
            HANDED_ON,
            at,
            ticket.assigned_to_id,
            ticket.assigned_team_id,
        )


__all__ = [
    "FIRST_ANSWER",
    "HANDED_ON",
    "REOPENED",
    "BY_ITSELF",
    "SOLVED",
    "SOLVED_HELD",
    "UNSOLVED",
    "REOPEN_DAYS",
    "answered",
    "handed_on",
    "moved",
]
