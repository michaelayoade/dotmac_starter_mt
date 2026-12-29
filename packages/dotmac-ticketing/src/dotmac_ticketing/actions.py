"""The write layer: a service command plus its audit line, event and hook.

Every function here runs in the CALLER's save. None of them commits, rolls
back or opens a savepoint: the application owns the transaction, so a failure
anywhere leaves nothing half-saved. (The one savepoint left is the kernel's own
inside ``execute_once``, which the kernel owns and releases itself.)

Every command takes ONE typed ``TicketActor`` and a ``holds`` callable, and
reads the clock once. The rule for who may do what:

* ``staff``: needs the work permission for every command (internal notes too),
  and the administer permission where stated on the command.
* ``customer`` and ``employee`` (a requester): may open a ticket for themselves
  and add a PUBLIC reply with the application's ``RequesterProof``, nothing else;
  never an internal note, an edit, a move or an assignment. ``holds`` is not
  consulted. Opening with an assignee needs the same right as assigning.
* ``system``, ``rule``, ``import``: the application vouches for them (a timer,
  an assignment rule, an import run). ``holds`` is not consulted, so a rule
  cannot be stopped by a missing permission, and a person's rights are never
  borrowed for it.

The audit line, the event and the observers' ``changed`` call go through the
application's ports, and carry ids and codes only, never text typed by a person
(titles, descriptions, replies, reasons).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing import categories, confirmation, contracts, conversation, service
from dotmac_ticketing.contracts import (
    NO_GUARD,
    REQUESTER_KINDS,
    UNSET,
    CreateTicket,
    FieldChange,
    FileRef,
    Holds,
    MentionTarget,
    MoveRefused,
    MoveRequest,
    NameRequest,
    ReplyMade,
    RequesterProof,
    RequesterScope,
    TicketActor,
    TicketChange,
    TicketEdit,
    TicketFacts,
    TicketFilter,
    _Unset,
)
from dotmac_ticketing.lifecycle import (
    LifecycleClass,
    Status,
    TransitionError,
    check_transition,
)
from dotmac_ticketing.models import TenantTicket, TenantTicketComment
from dotmac_ticketing.ports import (
    AuditEntry,
    TicketEvent,
    TicketingPorts,
    due_dates,
    ticketing_ports,
)
from dotmac_ticketing.settings import read_settings
from dotmac_ticketing.vocabulary import UnknownReasonError

EVENT_CREATED = "ticketing.ticket.created"
EVENT_CHANGED = "ticketing.ticket.changed"
EVENT_STATUS = "ticketing.ticket.status_changed"
EVENT_COMMENTED = contracts.EVENT_COMMENTED
EVENT_ASSIGNED = contracts.EVENT_ASSIGNED
AUDIT_CREATE = "ticketing.ticket.create"
AUDIT_UPDATE = "ticketing.ticket.update"
AUDIT_TRANSITION = "ticketing.ticket.transition"
AUDIT_ASSIGN = "ticketing.ticket.assign"
AUDIT_COMMENT = "ticketing.comment.add"
AUDIT_MERGE = "ticketing.ticket.merge"
EVENT_MERGED = contracts.EVENT_MERGED

ADMINISTER = "ticketing.administer"
WORK = "ticketing.work"
MAX_KEY = 120

#: Statuses a person may move to from the screens (merging is not offered).
MOVABLE = tuple(s for s in Status if s is not Status.MERGED)


def next_statuses(current: str) -> list[Status]:
    out: list[Status] = []
    for target in MOVABLE:
        if target.value == current:
            continue
        try:
            check_transition(Status(current), target)
        except TransitionError:
            continue
        out.append(target)
    return out


def clean_key(value: str | None) -> str:
    key = (value or "").strip()
    if not key or len(key) > MAX_KEY or not key.isprintable():
        raise BadRequestError("a request key of 1 to 120 characters is required")
    return key


def _not_merged(ticket: TenantTicket | None) -> TenantTicket:
    """A merged ticket takes no reply, assignment or edit: the work went on in the
    ticket it was merged into."""
    assert ticket is not None
    if ticket.status == Status.MERGED.value:
        raise BadRequestError("a merged ticket takes no change", refusal="merged")
    return ticket


def _may(
    actor: TicketActor, holds: Holds, permission: str, *, customer_ok: bool = False
) -> None:
    """The rule in the module docstring, in one place."""
    if actor.trusted:
        return
    if actor.kind in REQUESTER_KINDS:
        if customer_ok:
            return
        raise ForbiddenError(
            f"a {actor.kind} cannot do this to a ticket", refusal="no_right"
        )
    if not holds(permission):
        raise ForbiddenError(
            f"this needs the {permission} permission", refusal="no_right"
        )


def _audit(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    action: str,
    ticket_id: UUID,
    details: Mapping[str, object],
) -> None:
    ports.recorder.audit(db, scope, AuditEntry(action, ticket_id, actor, details))


def _event(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    event_type: str,
    ticket_id: UUID,
    payload: Mapping[str, object],
) -> None:
    # Every event says whether the ticket is quiet, so a consumer never has to ask.
    quiet = bool(
        db.scalar(
            select(TenantTicket.quiet).where(
                TenantTicket.tenant_id == scope.tenant_id,
                TenantTicket.id == ticket_id,
            )
        )
    )
    ports.recorder.emit(
        db, scope, TicketEvent(event_type, ticket_id, {**payload, "quiet": quiet})
    )


def _who_ids(actor: TicketActor) -> dict[str, object]:
    """Who, for an event: kind, id and code only, never an address."""
    return {
        "actor_kind": actor.kind,
        "actor_id": str(actor.party_id) if actor.party_id else None,
        "actor_code": actor.ref,
    }


def _snapshot(t: TenantTicket) -> dict[str, object]:
    return {
        "title": t.title,
        "description": t.description,
        "priority": t.priority,
        "channel": t.channel,
        "tags": t.tags,
        "assigned_to_id": t.assigned_to_id,
        "assigned_team_id": t.assigned_team_id,
        "category_id": t.category_id,
        "status": t.status,
        "status_reason": t.status_reason,
    }


def _changed_fields(before: Mapping[str, object], t: TenantTicket) -> list[str]:
    after = _snapshot(t)
    return sorted(k for k in after if after[k] != before[k])


def _pair(before: object, after: object) -> FieldChange | None:
    if before == after:
        return None
    return FieldChange(
        None if before is None else str(before), None if after is None else str(after)
    )


_FINISHED = (LifecycleClass.RESOLVED, LifecycleClass.CLOSED)
_WORKING = (LifecycleClass.OPEN, LifecycleClass.WAITING)


def _class_of(status: object) -> LifecycleClass | None:
    try:
        return Status(str(status)).lifecycle_class
    except ValueError:
        return None


def _tag_text(tags: object) -> str | None:
    if not tags:
        return None
    return ",".join(sorted(str(t) for t in tags))  # type: ignore[attr-defined]


def _category_pair(
    db: Session, scope: TenantScope, before: object, after: object
) -> FieldChange | None:
    """The category's code before and after, or None when it did not change."""
    if before == after:
        return None
    codes = categories.codes_of(db, scope, [before, after])  # type: ignore[list-item]
    return _pair(codes.get(before), codes.get(after))  # type: ignore[arg-type]


def _tell(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    *,
    actor: TicketActor,
    command: str,
    at: datetime,
    before: Mapping[str, object],
    ticket: TenantTicket,
    reply: ReplyMade | None = None,
    created: bool = False,
    quiet: bool = False,
    due: FieldChange | None = None,
    merged_into: UUID | None = None,
    confirmation: FieldChange | None = None,
) -> None:
    """Tell every observer about the change, in the same save. A change made by
    an observer while it is being told (a rule that assigns, say) is QUEUED and
    delivered after every observer has seen the first one, so each observer sees
    versions in order."""
    after = _snapshot(ticket)
    _deliver(
        ports,
        db,
        scope,
        TicketChange(
            ticket_id=ticket.id,
            at=at,
            actor=actor,
            version=ticket.version,
            command=command,
            status=_pair(before["status"], after["status"]),
            reason=_pair(before["status_reason"], after["status_reason"]),
            priority=_pair(before["priority"], after["priority"]),
            due_at=due,
            team=_pair(before["assigned_team_id"], after["assigned_team_id"]),
            person=_pair(before["assigned_to_id"], after["assigned_to_id"]),
            channel=_pair(before["channel"], after["channel"]),
            tags=_pair(_tag_text(before["tags"]), _tag_text(after["tags"])),
            after=TicketFacts(
                status=ticket.status,
                priority=ticket.priority,
                channel=ticket.channel,
                assigned_team_id=ticket.assigned_team_id,
                assigned_to_id=ticket.assigned_to_id,
                tags=tuple(sorted(str(t) for t in ticket.tags or ())),
                category_path=categories.category_path(
                    db, scope=scope, category_id=ticket.category_id
                ),
                requested_by_id=ticket.requested_by_id,
            ),
            category=_category_pair(
                db, scope, before["category_id"], after["category_id"]
            ),
            reply=reply,
            created=created,
            quiet=quiet or bool(ticket.quiet),
            merged_into=merged_into,
            confirmation=confirmation,
            close_count=ticket.close_count,
            reopened=_class_of(before["status"]) in _FINISHED
            and _class_of(after["status"]) in _WORKING,
        ),
    )


def record_part(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    ticket: TenantTicket,
    *,
    expected_version: int,
    part: str,
    lines: Sequence[tuple[str, object, object]],
    at: datetime,
    reason: str | None = None,
    values: Mapping[str, object] | None = None,
) -> TenantTicket:
    """A change to what hangs off a ticket (people, links, relations): the ticket
    takes the next version, the history gets a line for each change, and the
    audit line, the event and the observers hear of it once. With no lines
    (nothing changes) nothing is written and nobody is told."""
    if not lines:
        return ticket
    before = _snapshot(ticket)
    old_version = ticket.version
    updated = service._apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=expected_version,
        values=values or {},
        actor=actor,
        origin=part,
        reason=reason,
        changes=lines,
        at=at,
    )
    _audit(
        ports,
        db,
        scope,
        actor,
        AUDIT_UPDATE,
        updated.id,
        {"part": part, "from_version": old_version, "version": updated.version},
    )
    _event(
        ports,
        db,
        scope,
        EVENT_CHANGED,
        updated.id,
        {
            "ticket_id": str(updated.id),
            "version": updated.version,
            "fields": [part],
            **_who_ids(actor),
        },
    )
    _tell(
        ports,
        db,
        scope,
        actor=actor,
        command=part,
        at=at,
        before=before,
        ticket=updated,
    )
    return updated


def link_customer(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    customer_id: UUID,
    reason: str,
    clear: Sequence[str] = (),
    taken_back: Callable[[], Sequence[tuple[str, object, object]]] | None = None,
    ports: TicketingPorts | None = None,
) -> TenantTicket:
    """Say whose a ticket is: one with no customer, or with the wrong one.

    Replacing a customer takes the administer right. What the earlier one could
    see ends with the save: the ticket and its file list follow the customer,
    what was said on it becomes internal (the new one doesn't inherit it), and a
    question waiting for their answer is withdrawn. A ticket the earlier
    customer wrote on stays theirs: open another. ``clear`` names references
    that are not the new customer's (service, invoice); ``taken_back`` withdraws
    what was queued for the earlier one and says, as history lines, what became
    of it."""
    _may(actor, holds, WORK)
    if actor.kind in REQUESTER_KINDS:
        raise ForbiddenError("a requester cannot say whose a ticket is")
    if not (reason := reason.strip()):
        raise BadRequestError("give a reason", refusal="reason_needed")
    ports = ports or ticketing_ports()
    ticket = _not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id, lock=True)
    )
    old = ticket.customer_id
    if old == customer_id:
        return ticket
    values: dict[str, object] = {"customer_id": customer_id}
    lines: list[tuple[str, object, object]] = [("customer_id", old, customer_id)]
    if old is not None:
        _may(actor, holds, ADMINISTER)
        if conversation.written_by_requester(db, scope=scope, ticket=ticket):
            raise ConflictError(
                "the customer wrote on this ticket", refusal="customer_wrote"
            )
        if hidden := conversation.keep_from_requester(db, scope=scope, ticket=ticket):
            lines.append(("comments_made_internal", None, hidden))
        if taken_back is not None:
            lines.extend(taken_back())
    # the requester follows, unless it is a member of staff or an employee
    if ticket.requester_kind in (None, "customer") and ticket.requested_by_id in (
        None,
        old,
    ):
        values.update(requested_by_id=customer_id, requester_kind="customer")
    for name in clear:
        values[name] = None
        lines.append((name, getattr(ticket, name), None))
    updated = record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="customer",
        lines=lines,
        at=_now(),
        reason=reason,
        values=values,
    )
    if old is not None:
        confirmation.withdraw_confirmation(
            db,
            scope=scope,
            actor=actor,
            holds=holds,
            ticket_id=ticket_id,
            expected_version=updated.version,
            ports=ports,
        )
    return updated


def announce_merge(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    *,
    source: TenantTicket,
    into_id: UUID,
    into_version: int,
    moved: Sequence[tuple[str, int]],
) -> None:
    """The audit line and the merged event (ids, versions and counts only)."""
    _audit(
        ports,
        db,
        scope,
        actor,
        AUDIT_MERGE,
        source.id,
        {
            "into": str(into_id),
            "version": source.version,
            "into_version": into_version,
            "moved": {name: count for name, count in moved},
        },
    )
    _event(
        ports,
        db,
        scope,
        EVENT_MERGED,
        source.id,
        {
            "ticket_id": str(source.id),
            "into_id": str(into_id),
            "version": source.version,
            "into_version": into_version,
            **_who_ids(actor),
        },
    )


_QUEUE_KEY = "dotmac_ticketing.change_queue"


def _deliver(
    ports: TicketingPorts, db: Session, scope: TenantScope, change: TicketChange
) -> None:
    queue: list[TicketChange] | None = db.info.get(_QUEUE_KEY)
    if queue is not None:  # an observer is running: wait for our turn
        queue.append(change)
        return
    queue = db.info[_QUEUE_KEY] = [change]
    try:
        while queue:
            current = queue.pop(0)
            for observer in ports.observers:
                observer.changed(db, scope, current)
    finally:
        db.info.pop(_QUEUE_KEY, None)


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(exc: Exception) -> BadRequestError:
    refusal = "reason_unknown" if isinstance(exc, UnknownReasonError) else "transition"
    return BadRequestError(str(exc), refusal=refusal)


# ── writes ──────────────────────────────────────────────────────────────────


_REQUESTER_MAY_NOT = (
    "quiet",
    "due_at",
    "opened_at",
    "tags",
    "people",
    "assigned_to_id",
    "assigned_team_id",
    "description_internal",
)


def _requester_command(
    actor: TicketActor, command: CreateTicket, scope: RequesterScope | None
) -> CreateTicket:
    """What a requester may open: refuse the staff fields, check who it is for,
    and default the requester to the actor."""
    defaults = CreateTicket(title="x")
    for name in _REQUESTER_MAY_NOT:
        if getattr(command, name) != getattr(defaults, name):
            raise ForbiddenError(f"a requester cannot set {name}")
    covered = scope.parties if scope is not None else frozenset()
    for_whom = command.requested_by_id
    if for_whom is None and command.requester_email is None:
        if command.requester_kind not in (None, actor.kind, "email"):
            raise ForbiddenError("a requester cannot set requester_kind")
        if actor.party_id is not None:
            return replace(
                command, requested_by_id=actor.party_id, requester_kind=actor.kind
            )
        return replace(command, requester_email=actor.email, requester_kind="email")
    if for_whom not in (None, actor.party_id) and for_whom not in covered:
        raise ForbiddenError("a requester can only open a ticket for themselves")
    # Identity comes only from what the application verified: the actor's own
    # address and the scope's verified addresses. Anything else is refused.
    allowed = {e.strip().casefold() for e in (scope.verified_emails if scope else ())}
    if actor.email:
        allowed.add(actor.email.strip().casefold())
    if command.requester_email is not None and (
        command.requester_email.strip().casefold() not in allowed
    ):
        raise ForbiddenError("a requester can only use a verified address")
    kind = command.requester_kind
    if kind is not None and kind not in (*REQUESTER_KINDS, "email"):
        raise ForbiddenError("a requester cannot set requester_kind")
    if kind not in (None, actor.kind, "email") and for_whom in (
        None,
        actor.party_id,
    ):
        raise ForbiddenError("a requester cannot set requester_kind")
    return command


def open_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    command: CreateTicket,
    key: str,
    on_created: Callable[[TenantTicket], None] | None = None,
    ports: TicketingPorts | None = None,
    requester: RequesterScope | None = None,
) -> service.TicketResult:
    """Create a ticket once per key. ``on_created`` runs only on the first
    creation, in the same save (the application's own facts about the ticket).

    A requester (customer or employee) opens only for themselves, or, with a
    ``requester`` scope the application proved (a reseller), for a customer that
    scope covers; they set only the title, description, category, priority, their
    links and contact details. Opened for nobody in particular, the ticket is the
    actor's own."""
    _may(actor, holds, WORK, customer_ok=True)
    if command.assigned_to_id is not None or command.assigned_team_id is not None:
        _may(actor, holds, ADMINISTER)  # the same right as the assign command
    if actor.kind in REQUESTER_KINDS:
        command = _requester_command(actor, command, requester)
    key = clean_key(key)
    ports = ports or ticketing_ports()
    at = _now()
    result = service._create_ticket(
        db,
        scope=scope,
        actor=actor,
        command=command,
        key=key,
        number=lambda: ports.next_number(db, scope, key),
        people=ports.people,
        at=at,
        ports=ports,
    )
    if result.replayed:
        return result
    ticket = result.ticket
    if on_created is not None:
        on_created(ticket)
    _audit(
        ports,
        db,
        scope,
        actor,
        AUDIT_CREATE,
        ticket.id,
        {"status": ticket.status, "priority": ticket.priority},
    )
    _event(
        ports,
        db,
        scope,
        EVENT_CREATED,
        ticket.id,
        {
            "ticket_id": str(ticket.id),
            "version": ticket.version,
            "status": ticket.status,
            "priority": ticket.priority,
            **_who_ids(actor),
        },
    )
    blank = dict.fromkeys(_snapshot(ticket))
    _tell(
        ports,
        db,
        scope,
        actor=actor,
        command="create",
        at=at,
        before=blank,
        ticket=ticket,
        created=True,
        quiet=command.quiet,
        due=_pair(None, command.due_at),
    )
    return result


def edit_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    edit: TicketEdit,
    ports: TicketingPorts | None = None,
) -> TenantTicket:
    _may(actor, holds, WORK)
    ports = ports or ticketing_ports()
    before_ticket = _not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    before = _snapshot(before_ticket)
    old_version = before_ticket.version
    old_due = due_dates(db, scope, [ticket_id]).get(ticket_id)
    new_due = old_due if edit.due_at is UNSET else edit.due_at
    due = _pair(old_due, new_due)
    at = _now()
    wanted = edit.category_code
    if wanted is not UNSET and wanted:
        chosen = categories.choose(
            db, scope, wanted, current_id=before_ticket.category_id
        )
        if chosen.id != before_ticket.category_id:
            categories.require_links(
                db,
                scope,
                chosen.id,
                categories.held_kinds(db, scope, ticket_id, ports),
            )
    ticket = service._update_ticket(
        db,
        scope=scope,
        actor=actor,
        ticket_id=ticket_id,
        expected_version=expected_version,
        changes=edit,
        at=at,
        people=ports.people,
    )
    if ticket.version != old_version:
        fields = _changed_fields(before, ticket)
        if due is not None:
            fields = sorted([*fields, "due_at"])
        _audit(
            ports,
            db,
            scope,
            actor,
            AUDIT_UPDATE,
            ticket.id,
            {"fields": fields, "version": ticket.version},
        )
        _event(
            ports,
            db,
            scope,
            EVENT_CHANGED,
            ticket.id,
            {
                "ticket_id": str(ticket.id),
                "version": ticket.version,
                "fields": fields,
                **_who_ids(actor),
            },
        )
        if before["assigned_team_id"] != ticket.assigned_team_id:
            _event(
                ports,
                db,
                scope,
                EVENT_ASSIGNED,
                ticket.id,
                {
                    "ticket_id": str(ticket.id),
                    "version": ticket.version,
                    "assignee_id": str(ticket.assigned_to_id)
                    if ticket.assigned_to_id
                    else None,
                    "team_id": str(ticket.assigned_team_id)
                    if ticket.assigned_team_id
                    else None,
                    **_who_ids(actor),
                },
            )
        _tell(
            ports,
            db,
            scope,
            actor=actor,
            command="edit",
            at=at,
            before=before,
            ticket=ticket,
            due=due,
        )
    return ticket


def _after_move(
    ports: TicketingPorts,
    db: Session,
    scope: TenantScope,
    actor: TicketActor,
    ticket: TenantTicket,
    before: Mapping[str, object],
    old_status: str,
    old_version: int,
    at: datetime,
    *,
    command: str = "move",
    merged_into: UUID | None = None,
) -> None:
    """The audit line, the event, the observers and the confirmation hook for a
    status move (one for a close, however many steps it took)."""
    if ticket.version != old_version:
        code = ticket.status_reason
        _audit(
            ports,
            db,
            scope,
            actor,
            AUDIT_TRANSITION,
            ticket.id,
            {
                "from": old_status,
                "to": ticket.status,
                "reason_code": code,
                "version": ticket.version,
            },
        )
        _event(
            ports,
            db,
            scope,
            EVENT_STATUS,
            ticket.id,
            {
                "ticket_id": str(ticket.id),
                "version": ticket.version,
                "from": old_status,
                "to": ticket.status,
                "reason_code": code,
                **_who_ids(actor),
            },
        )
        _tell(
            ports,
            db,
            scope,
            actor=actor,
            command=command,
            at=at,
            before=before,
            ticket=ticket,
            merged_into=merged_into,
        )
        # A waiting confirmation may have to be withdrawn (empty until T4).
        confirmation.after_move(
            db,
            scope=scope,
            actor=actor,
            ticket_id=ticket.id,
            before_status=old_status,
            after_status=ticket.status,
            ports=ports,
        )


_ROAD: list[Callable[..., TenantTicket]] = []


def bind_move_road(road: Callable[..., TenantTicket]) -> None:
    """The screens' declared actions, where they are composed: a status then
    moves only by them."""
    _ROAD[:] = [road]


def move_by_road(db: Session, **asked: Any) -> TenantTicket:
    """``move_ticket`` for a caller that is no button: bulk, a route."""
    return (_ROAD[0] if _ROAD else move_ticket)(db, **asked)


def move_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    target: Status,
    reason: str | None = None,
    ports: TicketingPorts | None = None,
) -> TenantTicket:
    # The command checks its own permissions: the route's check is a first line,
    # never the only one (a shared action route, a bulk run and the API all call
    # this with the viewer's real ``holds``).
    _may(actor, holds, WORK)
    if target is Status.CANCELLED:
        _may(actor, holds, ADMINISTER)
    ports = ports or ticketing_ports()
    before_ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert before_ticket is not None
    before = _snapshot(before_ticket)
    old_status, old_version = before_ticket.status, before_ticket.version
    if ports.guard is not NO_GUARD and (
        old_status != target.value or reason is not None
    ):
        verdict = ports.guard.may_move(  # type: ignore[union-attr]
            db,
            scope,
            MoveRequest(
                ticket_id=ticket_id,
                current=Status(old_status),
                target=target,
                reason=reason,
                actor=actor,
            ),
        )
        if not verdict.allowed:
            raise MoveRefused(verdict.reason or "this move is not allowed now")
    at = _now()
    if old_status != target.value and not (reason or "").strip():
        wanted = read_settings(db, scope=scope)
        if (
            target.lifecycle_class is LifecycleClass.WAITING
            and wanted.waiting_reason_required
        ) or (target is Status.CANCELLED and wanted.cancel_reason_required):
            raise BadRequestError(
                f"a reason is needed to move to {target.value}", refusal="reason_needed"
            )
    try:
        ticket = service._transition_ticket(
            db,
            scope=scope,
            actor=actor,
            ticket_id=ticket_id,
            expected_version=expected_version,
            target=target,
            reason=reason,
            at=at,
        )
    except (TransitionError, UnknownReasonError) as exc:
        raise _refused(exc) from exc
    _after_move(ports, db, scope, actor, ticket, before, old_status, old_version, at)
    return ticket


def assign(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    assignee_id: UUID | None,
    team_id: UUID | _Unset | None = UNSET,
    take: bool = False,
    source: str | None = None,
    ports: TicketingPorts | None = None,
    replace_chosen: bool = False,
) -> TenantTicket:
    """Hand a ticket to a person and/or a team, or take it. For staff the
    command checks its own rights: the work permission to take a ticket nobody
    holds (or that is already yours); the administer permission to assign to
    anyone, to take a ticket somebody else holds (that is assigning) and to
    unassign somebody else's. ``source`` is ``person`` or ``rule`` and by default
    follows the actor (a rule actor assigns as a rule)."""
    _may(actor, holds, WORK)
    ports = ports or ticketing_ports()
    chosen = source or ("rule" if actor.kind == "rule" else "person")
    before_ticket = _not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    before = _snapshot(before_ticket)
    old_assignee, old_version = before_ticket.assigned_to_id, before_ticket.version
    held_by_other = old_assignee not in (None, actor.party_id)
    at = _now()
    if take:
        if actor.kind != "staff":
            raise BadRequestError("only staff can take a ticket", refusal="staff_take")
        if held_by_other:
            _may(actor, holds, ADMINISTER)
            ticket = service._assign_ticket(
                db,
                scope=scope,
                actor=actor,
                ticket_id=ticket_id,
                expected_version=expected_version,
                assignee_id=actor.party_id,
                people=ports.people,
                at=at,
            )
        else:
            ticket = service._take_ticket(
                db,
                scope=scope,
                actor=actor,
                ticket_id=ticket_id,
                expected_version=expected_version,
                people=ports.people,
                at=at,
            )
    else:
        _may(actor, holds, ADMINISTER)
        ticket = service._assign_ticket(
            db,
            scope=scope,
            actor=actor,
            ticket_id=ticket_id,
            expected_version=expected_version,
            assignee_id=assignee_id,
            team_id=team_id,
            source=chosen,
            people=ports.people,
            at=at,
            replace_chosen=replace_chosen,
        )
    if ticket.version != old_version:
        _audit(
            ports,
            db,
            scope,
            actor,
            AUDIT_ASSIGN,
            ticket.id,
            {
                "from": str(old_assignee) if old_assignee else None,
                "to": str(ticket.assigned_to_id) if ticket.assigned_to_id else None,
                "team": str(ticket.assigned_team_id)
                if ticket.assigned_team_id
                else None,
                "taken": take,
                "source": chosen,
                "version": ticket.version,
            },
        )
        _event(
            ports,
            db,
            scope,
            EVENT_CHANGED,
            ticket.id,
            {
                "ticket_id": str(ticket.id),
                "version": ticket.version,
                "fields": _changed_fields(before, ticket),
                **_who_ids(actor),
            },
        )
        _event(
            ports,
            db,
            scope,
            EVENT_ASSIGNED,
            ticket.id,
            {
                "ticket_id": str(ticket.id),
                "version": ticket.version,
                "assignee_id": str(ticket.assigned_to_id)
                if ticket.assigned_to_id
                else None,
                "team_id": str(ticket.assigned_team_id)
                if ticket.assigned_team_id
                else None,
                **_who_ids(actor),
            },
        )
        _tell(
            ports,
            db,
            scope,
            actor=actor,
            command="assign",
            at=at,
            before=before,
            ticket=ticket,
        )
    return ticket


def reply(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    body: str,
    is_internal: bool,
    key: str,
    proof: RequesterProof | None,
    mentions: Sequence[MentionTarget] = (),
    file_refs: Sequence[FileRef] = (),
    ports: TicketingPorts | None = None,
) -> service.CommentResult:
    """A public reply or an internal note. Staff need the work permission for
    both; a requester may only reply in public, and only with the application's
    ``proof`` that they own this ticket (staff and trusted actors pass None)."""
    _may(actor, holds, WORK, customer_ok=not is_internal)
    if actor.kind in REQUESTER_KINDS and (
        proof is None or proof.ticket_id != ticket_id or proof.actor != actor
    ):
        raise ForbiddenError(
            "the application must prove this requester owns the ticket"
        )
    _not_merged(service.get_ticket(db, scope=scope, ticket_id=ticket_id, lock=True))
    key = clean_key(key)
    ports = ports or ticketing_ports()
    result = service._add_comment(
        db,
        scope=scope,
        actor=actor,
        ticket_id=ticket_id,
        body=body,
        is_internal=is_internal,
        key=key,
        at=_now(),
        mentions=mentions,
        file_refs=file_refs,
    )
    if not result.replayed:
        # Mentions and attached files (empty until T3 fills it in).
        conversation.after_reply(
            db,
            scope=scope,
            actor=actor,
            ticket_id=ticket_id,
            comment_id=result.comment.id,
            mentions=mentions,
            file_refs=file_refs,
            ports=ports,
        )
        ticket = service.get_ticket(db, scope=scope, ticket_id=ticket_id)
        assert ticket is not None
        _tell(
            ports,
            db,
            scope,
            actor=actor,
            command="reply",
            at=result.comment.created_at,
            before=_snapshot(ticket),
            ticket=ticket,
            reply=ReplyMade(
                result.comment.id,
                bool(result.comment.is_internal),
                str(result.comment.author_kind),
            ),
        )
        _audit(
            ports,
            db,
            scope,
            actor,
            AUDIT_COMMENT,
            ticket_id,
            {
                "comment_id": str(result.comment.id),
                "is_internal": bool(result.comment.is_internal),
            },
        )
        _event(
            ports,
            db,
            scope,
            EVENT_COMMENTED,
            ticket_id,
            {
                "ticket_id": str(ticket_id),
                "comment_id": str(result.comment.id),
                "is_internal": bool(result.comment.is_internal),
                "author_kind": str(result.comment.author_kind),
                **_who_ids(actor),
            },
        )
    return result


# ── reads for the adapters ──────────────────────────────────────────────────


def people_names(
    db: Session,
    scope: TenantScope,
    ids: Sequence[UUID | None],
    kind: Literal["staff", "customer", "employee"] = "staff",
) -> dict[UUID, str]:
    """Names for ids that are all of one kind (staff unless said otherwise)."""
    wanted = sorted({i for i in ids if i is not None}, key=str)
    if not wanted:
        return {}
    return dict(
        ticketing_ports().people.names(db, scope, NameRequest(kind, tuple(wanted)))
    )


def names_by_kind(
    db: Session,
    scope: TenantScope,
    pairs: Iterable[tuple[UUID | None, str | None]],
) -> dict[UUID, str]:
    """Names for (id, actor or author kind) pairs: one request per kind, so a
    customer's name is never looked up in the staff directory. A kind that has no
    directory (system, rule, import, unknown) has no name."""
    by_kind: dict[str, list[UUID | None]] = {}
    for party_id, kind in pairs:
        if party_id is not None and kind in ("staff", "customer", "employee"):
            by_kind.setdefault(kind, []).append(party_id)
    out: dict[UUID, str] = {}
    for kind, ids in by_kind.items():
        out.update(people_names(db, scope, ids, kind))  # type: ignore[arg-type]
    return out


@dataclass(frozen=True, slots=True)
class TicketPage:
    items: list[TenantTicket]
    total: int


def page_of_tickets(
    db: Session,
    *,
    scope: TenantScope,
    filters: TicketFilter,
    sort: str,
    descending: bool,
    limit: int,
    offset: int,
) -> TicketPage:
    """The page and the count come from one filter, so they always agree."""
    return TicketPage(
        service.list_tickets(
            db,
            scope=scope,
            filters=filters,
            sort=sort,
            descending=descending,
            limit=limit,
            offset=offset,
        ),
        service.count_tickets(db, scope=scope, filters=filters),
    )


def comments_for(
    db: Session,
    scope: TenantScope,
    ticket_id: UUID,
    include_internal: bool,
    include_removed: bool = False,
) -> list[TenantTicketComment]:
    """Removed comments are left out unless asked for; the caller shows a
    removed one as "removed", with its text only to `can_see_removed_text`."""
    return service.list_comments(
        db,
        scope=scope,
        ticket_id=ticket_id,
        include_internal=include_internal,
        include_removed=include_removed,
    )


def can_see_removed_text(holds: Holds) -> bool:
    """The text of a removed comment is for administrators only."""
    return holds(ADMINISTER)


__all__ = [
    "ADMINISTER",
    "MOVABLE",
    "WORK",
    "Holds",
    "TicketPage",
    "assign",
    "can_see_removed_text",
    "clean_key",
    "comments_for",
    "edit_ticket",
    "move_ticket",
    "names_by_kind",
    "next_statuses",
    "open_ticket",
    "page_of_tickets",
    "people_names",
    "reply",
]
