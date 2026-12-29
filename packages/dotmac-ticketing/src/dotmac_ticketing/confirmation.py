"""Asking the customer to confirm a fix, and what they answer.

Every function runs in the CALLER's save (flush only, never commit, rollback or
connection) and takes ``scope`` as a keyword, like the commands in
``actions.py``.

The states of one round, and what may happen to each (anything else is refused
or, where stated, answered with the round as it is):

==============  =========  =========  ============  =========
 now \\ event    confirm    dispute    wait over     withdraw
==============  =========  =========  ============  =========
 (none)          refused    refused    nothing       nothing
 asked           confirmed  disputed   auto_confirm  withdrawn
 confirmed       same: as   refused    nothing       nothing
                 it is
 disputed        refused    same: as   nothing       nothing
                            it is
 auto_confirmed  same: as   refused    nothing       nothing
                 it is
 withdrawn       refused    refused    nothing       nothing
==============  =========  =========  ============  =========

* A settled round never changes. The same answer given again (a link opened
  twice, a retry) returns the round as it is and changes nothing; the opposite
  answer is refused. Two answers at once: the round row is locked, so one wins
  and the other finds it settled.
* ``confirm`` closes the ticket (it was resolved; closing is the same round, so
  the close count does not move). ``dispute`` puts it back to open. The wait
  being over closes it only while ``auto_confirm`` is on.
* A new round is a new row; a ticket has at most one round waiting.
* The one-time link: ``ask_confirmation`` returns the token ONCE; only its
  SHA-256 digest is stored. A digest that arrived by import opens the same way.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.app_keys import given_before_restore
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError, NotFoundError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import execute_once
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_ticketing import service
from dotmac_ticketing.contracts import (
    EVENT_CONFIRMATION_ASKED,
    EVENT_CONFIRMATION_SETTLED,
    NO_GUARD,
    REQUESTER_KINDS,
    ConfirmationVia,
    ConfirmationView,
    FieldChange,
    Holds,
    MoveRequest,
    RequesterProof,
    StaleTicketVersion,
    TicketActor,
)
from dotmac_ticketing.lifecycle import LifecycleClass, Status
from dotmac_ticketing.models import TenantTicket, TicketConfirmation
from dotmac_ticketing.ports import TicketingPorts, ticketing_ports
from dotmac_ticketing.settings import read_settings

# The event names are the contract's constants, the one source (the manifest
# declares the same strings).
_LOG = logging.getLogger(__name__)
AUDIT_ASK = "ticketing.confirmation.ask"
AUDIT_SETTLE = "ticketing.confirmation.settle"
WAKE_PURPOSE = "confirmations"
_ASK_SCOPE = "ticketing.confirmation.ask"
_VIAS = ("staff", "customer", "link", "timer")
_TIMER = TicketActor("system", ref="confirmation-timer")
_LINK = TicketActor("system", ref="confirmation-link")


class ConfirmationRefused(BadRequestError):
    """The move the state table does not allow (a settled round answered the
    other way, a withdrawn round answered at all, nothing waiting)."""


class ConfirmationBlocked(ConfirmationRefused):
    """The application's closing guard says the ticket cannot move now. The
    round stays as it was (asked) and is tried again later."""


@dataclass(frozen=True, slots=True)
class SettleRun:
    """What one run of the wait-over job did: rounds settled, rounds the guard
    held back (tried again next run), rounds that failed (logged, left as
    they were, tried again next run) and ``skipped``: due tickets another save
    held at that moment, left asked for the next run."""

    settled: int = 0
    blocked: int = 0
    failed: int = 0
    skipped: int = 0


class _InUse(Exception):
    """A due ticket is held by another save (internal to the timer run)."""


def _now() -> datetime:
    return datetime.now(UTC)


def _rules():  # type: ignore[no-untyped-def]
    from dotmac_ticketing import actions

    return actions


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _view(
    row: TicketConfirmation, token: str | None = None, *, staff: bool = False
) -> ConfirmationView:
    """The note a staff member left is for staff: a customer or a link holder
    never gets it."""
    return ConfirmationView(
        ticket_id=row.ticket_id,
        round=row.round,
        state=row.state,  # type: ignore[arg-type]
        asked_at=row.asked_at,
        due_at=row.due_at,
        settled_at=row.settled_at,
        settled_via=row.settled_via,
        note=row.note if staff else None,
        token=token,
    )


def _latest(
    db: Session, scope: TenantScope, ticket_id: UUID, *, lock: bool
) -> TicketConfirmation | None:
    statement = (
        select(TicketConfirmation)
        .where(
            TicketConfirmation.tenant_id == scope.tenant_id,
            TicketConfirmation.ticket_id == ticket_id,
        )
        .order_by(TicketConfirmation.round.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _lock_ticket(
    db: Session, scope: TenantScope, ticket_id: UUID, *, skip_locked: bool = False
) -> TenantTicket | None:
    """The ticket row first, always: every command here locks the ticket and
    only then the round, as ``move_ticket`` does, so two of them never wait on
    each other. With ``skip_locked`` (the timer run, which keeps its locks for
    the whole save) a ticket someone else holds is not waited for: None comes
    back and the next run takes it."""
    statement = (
        select(TenantTicket)
        .where(TenantTicket.tenant_id == scope.tenant_id, TenantTicket.id == ticket_id)
        .with_for_update(skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )
    ticket = db.scalar(statement)
    if ticket is None and not skip_locked:
        raise NotFoundError("ticket not found")
    return ticket


def _guard(
    db: Session,
    scope: TenantScope,
    ports: TicketingPorts,
    ticket: TenantTicket,
    target: Status,
    actor: TicketActor,
    *,
    neutral: bool,
) -> None:
    """The application's move guard, asked as ``move_ticket``
    asks it. A refusal leaves the round asked."""
    if ports.guard is NO_GUARD:
        return
    verdict = ports.guard.may_move(  # type: ignore[union-attr]
        db,
        scope,
        MoveRequest(
            ticket_id=ticket.id,
            current=Status(ticket.status),
            target=target,
            reason=None,
            actor=actor,
        ),
    )
    if not verdict.allowed:
        raise ConfirmationBlocked(
            "this cannot be completed right now"
            if neutral
            else (verdict.reason or "this move is not allowed now")
        )


def _wake(db: Session, scope: TenantScope, ports: TicketingPorts) -> None:
    """Tell the application when the earliest waiting round falls due (a hint:
    the slow repeating job heals a lost wake)."""
    if ports.wake is None:
        return
    due = db.scalar(
        select(func.min(TicketConfirmation.due_at)).where(
            TicketConfirmation.tenant_id == scope.tenant_id,
            TicketConfirmation.state == "asked",
            TicketConfirmation.due_at.is_not(None),
        )
    )
    ports.wake.wake_at(db, scope, WAKE_PURPOSE, due)


def _record(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    *,
    row: TicketConfirmation,
    asked: bool,
    audit: str,
    before_state: str | None,
    ticket: TenantTicket,
    before: Mapping[str, object],
    at: datetime,
) -> None:
    """The audit line, the event (ids and codes only) and ONE observer call that
    carries both the ticket's status change and the round's state change."""
    rules = _rules()
    details = {
        "ticket_id": str(ticket.id),
        "round": row.round,
        "state": row.state,
        "via": row.settled_via,
        "version": ticket.version,
    }
    rules._audit(ports, db, scope, actor, audit, ticket.id, details)
    if asked:
        rules._event(
            ports,
            db,
            scope,
            EVENT_CONFIRMATION_ASKED,
            ticket.id,
            {**details, **rules._who_ids(actor)},
        )
    else:
        rules._event(
            ports,
            db,
            scope,
            EVENT_CONFIRMATION_SETTLED,
            ticket.id,
            {**details, **rules._who_ids(actor)},
        )
    if before["status"] != ticket.status:
        rules._event(
            ports,
            db,
            scope,
            rules.EVENT_STATUS,
            ticket.id,
            {
                "ticket_id": str(ticket.id),
                "version": ticket.version,
                "from": before["status"],
                "to": ticket.status,
                "reason_code": ticket.status_reason,
                **rules._who_ids(actor),
            },
        )
    rules._tell(
        ports,
        db,
        scope,
        actor=actor,
        command="confirmation",
        at=at,
        before=before,
        ticket=ticket,
        confirmation=FieldChange(before_state, row.state),
    )


def _raise_version(
    db: Session,
    scope: TenantScope,
    ticket: TenantTicket,
    actor: TicketActor,
    origin: str,
    at: datetime,
) -> TenantTicket:
    return service._apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=ticket.version,
        values={},
        actor=actor,
        origin=origin,
        reason=None,
        changes=(),
        at=at,
    )


def _check_version(ticket: TenantTicket, expected_version: int) -> None:
    if ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )


# ── asking ──────────────────────────────────────────────────────────────────


def ask_confirmation(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    key: str,
    ports: TicketingPorts | None = None,
) -> ConfirmationView:
    """Ask the requester to confirm a resolved ticket. Returns the new round
    with the one-time ``token`` (a retry with the same key returns the round and
    no token). Staff or a trusted actor only; the tenant must have asked for it
    (``confirmation_enabled``)."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    if actor.kind in REQUESTER_KINDS:
        raise ForbiddenError("a requester cannot ask for their own confirmation")
    key = rules.clean_key(key)
    ports = ports or ticketing_ports()
    at = _now()
    fingerprint = fingerprint_of(
        {
            "actor": service._fingerprint_actor(actor),
            "ticket_id": str(ticket_id),
            "expected_version": expected_version,
        }
    )
    token = secrets.token_urlsafe(32)

    def operation(session: Session) -> Mapping[str, object]:
        wanted = read_settings(session, scope=scope)
        if not wanted.confirmation_enabled:
            raise ConfirmationRefused("confirmation is not switched on")
        _lock_ticket(session, scope, ticket_id)
        ticket = service._load(session, scope, ticket_id)
        _check_version(ticket, expected_version)
        if Status(ticket.status).lifecycle_class is not LifecycleClass.RESOLVED:
            raise ConfirmationRefused("only a resolved ticket can be asked to confirm")
        latest = _latest(session, scope, ticket_id, lock=True)
        if latest is not None and latest.state == "asked":
            raise ConfirmationRefused("a confirmation is already waiting")
        before = rules._snapshot(ticket)
        row = TicketConfirmation(
            tenant_id=scope.tenant_id,
            ticket_id=ticket_id,
            round=(latest.round + 1) if latest is not None else 1,
            state="asked",
            asked_at=at,
            asked_by_id=actor.party_id,
            due_at=at + timedelta(hours=wanted.confirmation_hours),
            token_digest=_digest(token),
            token_expires_at=at + timedelta(hours=wanted.confirmation_link_hours),
            created_at=at,
            updated_at=at,
        )
        session.add(row)
        session.flush()
        ticket = _raise_version(session, scope, ticket, actor, "confirmation_ask", at)
        _record(
            ports,
            session,
            scope,
            actor,
            row=row,
            asked=True,
            audit=AUDIT_ASK,
            before_state=None,
            ticket=ticket,
            before=before,
            at=at,
        )
        _wake(session, scope, ports)
        return {"round": row.round}

    outcome = execute_once(
        db,
        tenant_id=scope.tenant_id,
        scope=_ASK_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )
    row = _latest(db, scope, ticket_id, lock=False)
    assert row is not None
    first = int(outcome.result["round"]) == row.round and row.state == "asked"
    # The token exists only for the call that made the round.
    return _view(row, token if first and not outcome.replayed else None)


# ── answering ───────────────────────────────────────────────────────────────


def _answerer(
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    via: ConfirmationVia,
    proof: RequesterProof | str | None,
    row: TicketConfirmation | None,
    at: datetime,
) -> TicketActor:
    """Who is answering, and may they. Returns the actor the ticket's history
    records (the person, or the link or timer as a system actor)."""
    rules = _rules()
    if via not in _VIAS or via == "timer":
        raise BadRequestError("answer through staff, customer or link")
    if via == "staff":
        if actor.kind != "staff" and not actor.trusted:
            raise ForbiddenError("only staff answer as staff")
        rules._may(actor, holds, rules.WORK)
        return actor
    if via == "customer":
        if (
            actor.kind not in REQUESTER_KINDS
            or not isinstance(proof, RequesterProof)
            or proof.ticket_id != ticket_id
            or proof.actor != actor
        ):
            raise ForbiddenError("the requester must prove they own this ticket")
        return actor
    if not isinstance(proof, str) or not proof:
        raise ForbiddenError("a link answer needs its token")
    if (
        row is None
        or row.token_digest != _digest(proof)
        or given_before_restore(db, row.asked_at)
    ):
        raise ForbiddenError("this link does not belong to this ticket")
    if row.state == "asked" and row.token_expires_at is not None:
        if row.token_expires_at <= at:
            raise ConfirmationRefused("this link has expired")
    return _LINK


def _answer(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    via: ConfirmationVia,
    proof: RequesterProof | str | None,
    outcome: str,
    note: str | None,
    ports: TicketingPorts | None,
    now: datetime | None,
) -> ConfirmationView:
    ports = ports or ticketing_ports()
    at = now or _now()
    _lock_ticket(db, scope, ticket_id)  # the ticket first, then the round
    row = _latest(db, scope, ticket_id, lock=True)
    recorded = _answerer(db, scope, actor, holds, ticket_id, via, proof, row, at)
    if row is None:
        raise ConfirmationRefused("nothing was asked of this ticket")
    if row.state == outcome or (
        outcome == "confirmed" and row.state == "auto_confirmed"
    ):
        return _view(row, staff=via == "staff")  # same answer again: nothing changes
    if row.state != "asked":
        raise ConfirmationRefused(f"this confirmation is already {row.state}")
    target = Status.CLOSED if outcome == "confirmed" else Status.OPEN
    _guard(
        db,
        scope,
        ports,
        service._load(db, scope, ticket_id),
        target,
        recorded,
        neutral=via != "staff",
    )
    return _settle(
        db,
        scope=scope,
        ports=ports,
        row=row,
        outcome=outcome,
        target=target,
        recorded=recorded,
        via=via,
        by_kind=actor.kind if via != "link" else "link",
        by_id=actor.party_id,
        note=note,
        expected_version=expected_version if via in ("staff", "customer") else None,
        at=at,
        staff=via == "staff",
    )


def _settle(
    db: Session,
    *,
    scope: TenantScope,
    ports: TicketingPorts,
    row: TicketConfirmation,
    outcome: str,
    target: Status,
    recorded: TicketActor,
    via: str,
    by_kind: str | None,
    by_id: UUID | None,
    note: str | None,
    expected_version: int | None,
    at: datetime,
    staff: bool = False,
) -> ConfirmationView:
    rules = _rules()
    ticket = service._load(db, scope, row.ticket_id)
    if expected_version is not None:
        _check_version(ticket, expected_version)
    before = rules._snapshot(ticket)
    previous = row.state
    row.state = outcome
    row.settled_at = at
    row.settled_via = via
    row.settled_by_kind = by_kind
    row.settled_by_id = by_id
    row.note = (note or "").strip() or None
    row.updated_at = at
    db.flush()
    # nobody pressed a status button: the answer, or the wait running out
    from dotmac_ticketing.manifest import module  # it imports this module

    step = "close" if target is Status.CLOSED else "reopen"
    with acting(db, module, TenantTicket, step, cause="confirmation"):
        ticket = service._transition_ticket(
            db,
            scope=scope,
            actor=recorded,
            ticket_id=row.ticket_id,
            expected_version=ticket.version,
            target=target,
            at=at,
        )
    _record(
        ports,
        db,
        scope,
        recorded,
        row=row,
        asked=False,
        audit=AUDIT_SETTLE,
        before_state=previous,
        ticket=ticket,
        before=before,
        at=at,
    )
    _wake(db, scope, ports)
    return _view(row, staff=staff)


def confirm(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    via: ConfirmationVia,
    proof: RequesterProof | str | None,
    ports: TicketingPorts | None = None,
    now: datetime | None = None,
) -> ConfirmationView:
    """The fix is accepted: the ticket closes. ``proof`` is the requester's
    proof for ``customer``, the one-time token for ``link``, nothing for
    ``staff``. ``expected_version`` is checked for staff and customer answers; a
    link carries no version."""
    return _answer(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket_id,
        expected_version=expected_version,
        via=via,
        proof=proof,
        outcome="confirmed",
        note=None,
        ports=ports,
        now=now,
    )


def dispute(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    via: ConfirmationVia,
    proof: RequesterProof | str | None,
    note: str | None,
    ports: TicketingPorts | None = None,
    now: datetime | None = None,
) -> ConfirmationView:
    """The fix is not accepted: the ticket goes back to open. The note is kept
    on the round (never in an event or an audit line)."""
    return _answer(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket_id,
        expected_version=expected_version,
        via=via,
        proof=proof,
        outcome="disputed",
        note=note,
        ports=ports,
        now=now,
    )


# ── withdrawing, opening a link, the wait being over ────────────────────────


def _withdraw(
    db: Session,
    scope: TenantScope,
    ports: TicketingPorts,
    actor: TicketActor,
    row: TicketConfirmation,
    at: datetime,
    *,
    raise_version: bool,
) -> ConfirmationView:
    rules = _rules()
    ticket = service._load(db, scope, row.ticket_id)
    before = rules._snapshot(ticket)
    row.state = "withdrawn"
    row.settled_at = at
    row.settled_via = "staff"
    row.settled_by_kind = actor.kind
    row.settled_by_id = actor.party_id
    row.updated_at = at
    db.flush()
    if raise_version:
        ticket = _raise_version(db, scope, ticket, actor, "confirmation_withdraw", at)
    _record(
        ports,
        db,
        scope,
        actor,
        row=row,
        asked=False,
        audit=AUDIT_SETTLE,
        before_state="asked",
        ticket=ticket,
        before=before,
        at=at,
    )
    _wake(db, scope, ports)
    return _view(row, staff=True)


def withdraw_confirmation(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    ports: TicketingPorts | None = None,
) -> ConfirmationView | None:
    """Staff take the question back. Nothing waiting: nothing happens (None)."""
    rules = _rules()
    rules._may(actor, holds, rules.WORK)
    if actor.kind in REQUESTER_KINDS:
        raise ForbiddenError("a requester cannot withdraw the question")
    ports = ports or ticketing_ports()
    _lock_ticket(db, scope, ticket_id)
    row = _latest(db, scope, ticket_id, lock=True)
    if row is None or row.state != "asked":
        return None
    ticket = service._load(db, scope, ticket_id)
    _check_version(ticket, expected_version)
    return _withdraw(db, scope, ports, actor, row, _now(), raise_version=True)


def open_link(
    db: Session,
    *,
    scope: TenantScope,
    token: str,
    now: datetime | None = None,
) -> ConfirmationView:
    """What a link points at. An unknown link is not found; a link that has
    expired while the question still waits is refused. Opening records the first
    time (once) and changes nothing else, so a link opened twice is harmless and
    a digest that came with an import opens like any other."""
    at = now or _now()
    digest = _digest(token or "")
    # The ticket first, then the round, as every command here: find the ticket
    # without a lock, lock it, and only then lock the round.
    ticket_id = db.scalar(
        select(TicketConfirmation.ticket_id).where(
            TicketConfirmation.tenant_id == scope.tenant_id,
            TicketConfirmation.token_digest == digest,
        )
    )
    if ticket_id is None:
        raise NotFoundError("this link is not known")
    _lock_ticket(db, scope, ticket_id)
    row = db.scalar(
        select(TicketConfirmation)
        .where(
            TicketConfirmation.tenant_id == scope.tenant_id,
            TicketConfirmation.token_digest == digest,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or given_before_restore(db, row.asked_at):
        raise NotFoundError("this link is not known")
    if (
        row.state == "asked"
        and row.token_expires_at is not None
        and row.token_expires_at <= at
    ):
        raise ConfirmationRefused("this link has expired")
    # Only a round still waiting records its first opening: a settled round never
    # changes, and a late opening just shows it as it is.
    if row.state == "asked" and row.token_opened_at is None:
        row.token_opened_at = at
        db.flush()
    return _view(row)


def due_tickets(
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    limit: int = 200,
    exclude: Sequence[UUID] = (),
) -> list[UUID]:
    """The tickets whose waiting round has passed its time, oldest first;
    ``exclude`` leaves out tickets a run has already tried."""
    if limit < 1:
        raise BadRequestError("limit must be positive")
    where = [
        TicketConfirmation.tenant_id == scope.tenant_id,
        TicketConfirmation.state == "asked",
        TicketConfirmation.due_at.is_not(None),
        TicketConfirmation.due_at <= now,
    ]
    if exclude:
        where.append(TicketConfirmation.ticket_id.not_in(list(exclude)))
    return list(
        db.scalars(
            select(TicketConfirmation.ticket_id)
            .where(*where)
            .order_by(TicketConfirmation.due_at, TicketConfirmation.id)
            .limit(limit)
        )
    )


def settle_ticket(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    now: datetime,
    ports: TicketingPorts | None = None,
) -> ConfirmationView | None:
    """The wait is over for one ticket: with ``auto_confirm`` on the round is
    auto-confirmed and the ticket closes; with it off nothing happens. The
    setting is always read here; a caller cannot override it."""
    return _settle_one(
        db, scope=scope, ticket_id=ticket_id, now=now, ports=ports, auto_confirm=None
    )


def _settle_one(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    now: datetime,
    ports: TicketingPorts | None,
    auto_confirm: bool | None,
    skip_locked: bool = False,
) -> ConfirmationView | None:
    """The wait is over for one ticket: with ``auto_confirm`` on the round is
    auto-confirmed and the ticket closes; with it off nothing happens. Safe to
    repeat (a settled or not-yet-due round is left as it is). One ticket per
    call, so a caller can give each its own save. ``auto_confirm`` is the setting
    as ``settle_due`` already read it (None: read it here); it is internal."""
    ports = ports or ticketing_ports()
    # the ticket first, then the round
    if _lock_ticket(db, scope, ticket_id, skip_locked=skip_locked) is None:
        # Only with skip_locked: either another save holds the ticket (left
        # asked for the next run) or it is gone (a failure, not a skip).
        exists = db.scalar(
            select(TenantTicket.id).where(
                TenantTicket.tenant_id == scope.tenant_id,
                TenantTicket.id == ticket_id,
            )
        )
        if exists is None:
            raise NotFoundError("ticket not found")
        raise _InUse
    row = _latest(db, scope, ticket_id, lock=True)
    if (
        row is None
        or row.state != "asked"
        or row.due_at is None
        or row.due_at > now
        or not (
            read_settings(db, scope=scope).auto_confirm
            if auto_confirm is None
            else auto_confirm
        )
    ):
        return None if row is None else _view(row)
    _guard(
        db,
        scope,
        ports,
        service._load(db, scope, ticket_id),
        Status.CLOSED,
        _TIMER,
        neutral=False,
    )
    return _settle(
        db,
        scope=scope,
        ports=ports,
        row=row,
        outcome="auto_confirmed",
        target=Status.CLOSED,
        recorded=_TIMER,
        via="timer",
        by_kind="system",
        by_id=None,
        note=None,
        expected_version=None,
        at=now,
    )


def settle_due(
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    limit: int = 200,
    ports: TicketingPorts | None = None,
) -> SettleRun:
    """Settle waiting rounds whose time has passed, up to ``limit`` settled.
    Each ticket runs in its own savepoint. One the guard holds back, or that
    fails, is counted, logged (ids only) and left asked for the next run; the
    run moves past it, so bad rounds never block good ones. The auto-confirm
    setting is read once, first; with it off the run locks nothing."""
    settled = blocked = failed = skipped = 0
    tried: list[UUID] = []
    # Read once: with it off, nothing here locks anything.
    auto_confirm = read_settings(db, scope=scope).auto_confirm
    while auto_confirm and settled < limit:
        page = due_tickets(
            db, scope=scope, now=now, limit=min(200, limit), exclude=tried
        )
        if not page:
            break
        for ticket_id in page:
            tried.append(ticket_id)
            try:
                with conflict_savepoint(db):
                    view = _settle_one(
                        db,
                        scope=scope,
                        ticket_id=ticket_id,
                        now=now,
                        ports=ports,
                        auto_confirm=auto_confirm,
                        skip_locked=True,
                    )
            except _InUse:
                skipped += 1
                continue
            except ConfirmationBlocked:
                blocked += 1
                _LOG.warning("confirmation held back by the guard: %s", ticket_id)
                continue
            except Exception:
                failed += 1
                _LOG.exception("confirmation could not be settled: %s", ticket_id)
                continue
            if view is not None and view.state == "auto_confirmed":
                settled += 1
                if settled >= limit:
                    break
    return SettleRun(settled, blocked, failed, skipped)


def after_move(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    before_status: str,
    after_status: str,
    ports: TicketingPorts | None = None,
) -> None:
    """Called by ``actions.move_ticket`` once a move is saved. A waiting question is withdrawn when the
    ticket leaves ``resolved`` by another way than the answer (staff reopen, cancel or close it)."""
    if after_status == "resolved":
        return
    _lock_ticket(db, scope, ticket_id)
    row = _latest(db, scope, ticket_id, lock=True)
    if row is None or row.state != "asked":
        return
    _withdraw(
        db,
        scope,
        ports or ticketing_ports(),
        actor,
        row,
        _now(),
        raise_version=False,
    )


__all__ = [
    "AUDIT_ASK",
    "AUDIT_SETTLE",
    "WAKE_PURPOSE",
    "ConfirmationBlocked",
    "ConfirmationRefused",
    "SettleRun",
    "after_move",
    "ask_confirmation",
    "confirm",
    "dispute",
    "due_tickets",
    "open_link",
    "settle_due",
    "settle_ticket",
    "withdraw_confirmation",
]
