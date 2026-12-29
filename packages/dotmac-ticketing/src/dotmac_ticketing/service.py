"""Tenant ticket decisions; the caller owns the transaction (flush only).

One writer: a ticket's fields change only through the commands here, and every
changed field writes one `ticket_changes` line in the same transaction. The
commands are private (`_create_ticket`, ...): the public, guarded ones are in
`dotmac_ticketing.actions`, which checks the actor's rights, asks the guard and
tells the application's observers. One command reads the clock once (`at`), so
every line, timestamp and observer call of a command carries the same time.

* **Concurrency.** Each command compares `expected_version` and bumps it in ONE
  `UPDATE ... WHERE version = :expected`. Of two writers on one version exactly
  one updates a row; the other raises `StaleTicketVersion` (a `ConflictError`).
* **At most once.** `create_ticket` and `add_comment` run under the kernel's
  `execute_once`; the same key returns the same row, a different request on a
  used key is refused.
* **Tenancy.** Every query names the tenant and PostgreSQL row-level security
  repeats it. Only the tenant plane has commands. The application supplies
  people through a port and the core reads no identity table. The platform
  plane's writers are a named gap.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from enum import Enum
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import under_a_rule
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.idempotency import execute_once
from dotmac_kernel.query import escape_like
from dotmac_kernel.recycle_bin import awaits_removal
from sqlalchemy import Select, String, case, cast, func, or_, select, update
from sqlalchemy.orm import Session

from dotmac_ticketing import categories, facts
from dotmac_ticketing.contracts import (
    REQUESTER_KINDS,
    SOURCES,
    TRUSTED_KINDS,
    UNSET,
    AssignCheck,
    ChosenByPerson,
    CreateTicket,
    FileRef,
    LinkRef,
    MentionTarget,
    Priority,
    StaleTicketVersion,
    TicketActor,
    TicketEdit,
    TicketFilter,
    TicketNotAssignable,
    _Unset,
)
from dotmac_ticketing.lifecycle import (
    LifecycleClass,
    Status,
    check_transition,
    is_open,
)
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketCategory,
    TicketLinkRow,
    TicketPerson,
    TicketRelation,
)
from dotmac_ticketing.ports import (
    PeoplePort,
    TicketingPorts,
    TicketingPortsNotInstalled,
    due_dates,
    ticketing_ports,
)
from dotmac_ticketing.reasons import resolve_reason
from dotmac_ticketing.rights import refuse_rule_over_person
from dotmac_ticketing.settings import read_settings

_MAX_TITLE = 255
_MAX_NUMBER = 50
_MAX_REASON = 500
_MAX_BODY = 20_000

_CREATE_SCOPE = "ticketing.ticket.create"
_COMMENT_SCOPE = "ticketing.comment.add"

_PRIORITY_RANK = case(
    {"low": 1, "medium": 2, "high": 3, "urgent": 4},
    value=TenantTicket.priority,
    else_=0,
)
_SORTS = {
    "created_at": TenantTicket.created_at,
    "updated_at": TenantTicket.updated_at,
    "number": TenantTicket.number,
    "status": TenantTicket.status,
    "priority": _PRIORITY_RANK,
}


class TicketResult(NamedTuple):
    ticket: TenantTicket
    replayed: bool


class CommentResult(NamedTuple):
    comment: TenantTicketComment
    replayed: bool


# ── helpers ─────────────────────────────────────────────────────────────────


def check_link(link: LinkRef) -> None:
    """The size rules for a link, the same at open and when a link is added."""
    if (link.ref_id is None) == (link.ref_text is None):
        raise BadRequestError("a link names exactly one of an id or a text")
    if link.ref_text is not None and not link.ref_text:
        # or a category's needed link would be met by nothing
        raise BadRequestError("link text must say something")
    if link.ref_text is not None and len(link.ref_text) > 180:
        raise BadRequestError("link text must be at most 180 characters")
    if link.label is not None and len(link.label) > 200:
        raise BadRequestError("link label must be at most 200 characters")


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return json.dumps(list(value), separators=(",", ":"))
    return str(value)


def _require_due_holder(
    db: Session, scope: TenantScope, ports: TicketingPorts | None, *, quiet: bool
) -> None:
    """A due date that nothing would keep is refused, never dropped."""
    holder = None if ports is None else ports.due
    if holder is None or quiet or not holder.can_hold(db, scope):
        raise BadRequestError("a due date cannot be kept for this ticket")


def _clean_reason(reason: str | None) -> str | None:
    if reason is None or not reason.strip():
        return None
    if len(reason.strip()) > _MAX_REASON:
        raise BadRequestError(
            f"reason must be at most {_MAX_REASON} characters", refusal="reason_long"
        )
    return reason.strip()


def _title(value: str) -> str:
    title = value.strip()
    if not title:
        raise BadRequestError("title must not be empty", refusal="title_empty")
    if len(title) > _MAX_TITLE:
        raise BadRequestError(
            f"title must be at most {_MAX_TITLE} characters", refusal="title_long"
        )
    return title


def _tags(value: Sequence[str] | None) -> list[str] | None:
    if value is None:
        return None
    return [tag.strip() for tag in value if tag.strip()]


def lock_tickets(
    db: Session,
    *,
    scope: TenantScope,
    ticket_ids: Sequence[UUID],
    skip_locked: bool = False,
) -> frozenset[UUID]:
    """Lock these tickets' rows, in id order, until the end of the save, and
    return the ids locked. With ``skip_locked`` a row another save holds is left
    out instead of waited for."""
    return frozenset(
        db.scalars(
            select(TenantTicket.id)
            .where(
                TenantTicket.tenant_id == _tenant(scope),
                TenantTicket.id.in_(list(ticket_ids)),
            )
            .order_by(TenantTicket.id)
            .with_for_update(skip_locked=skip_locked)
        )
    )


def existing_ticket_ids(
    db: Session, *, scope: TenantScope, ticket_ids: Sequence[UUID]
) -> frozenset[UUID]:
    """Which of these ids are tickets of this tenant. Locks nothing."""
    return frozenset(
        db.scalars(
            select(TenantTicket.id).where(
                TenantTicket.tenant_id == _tenant(scope),
                TenantTicket.id.in_(list(ticket_ids)),
            )
        )
    )


def open_tickets_with_due(
    db: Session, *, scope: TenantScope, after: UUID | None = None, limit: int = 200
) -> list[UUID]:
    """Ids of running tickets that carry a due date, in id order, after
    ``after``. Binned tickets are left out. Locks nothing."""
    running = [
        s.value
        for s in Status
        if s.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING)
    ]
    query = select(TenantTicket.id).where(
        TenantTicket.tenant_id == _tenant(scope),
        TenantTicket.due_at.is_not(None),
        TenantTicket.deleted_at.is_(None),
        TenantTicket.status.in_(running),
    )
    if after is not None:
        query = query.where(TenantTicket.id > after)
    return list(db.scalars(query.order_by(TenantTicket.id).limit(limit)))


def ticket_awaits_removal(db: Session, *, scope: TenantScope, ticket_id: UUID) -> bool:
    """Is this ticket in the recycle bin, still to be removed or restored?"""
    return awaits_removal(db, scope, TenantTicket, ticket_id)


def ticket_select() -> Select[Any]:
    """A selectable of tickets, for a report to join to its own rows. Columns:
    tenant_id, ticket_id, number, team_id, category_id, priority, status. The
    caller restricts it to its tenant."""
    return select(
        TenantTicket.tenant_id,
        TenantTicket.id.label("ticket_id"),
        TenantTicket.number,
        TenantTicket.assigned_team_id.label("team_id"),
        TenantTicket.category_id,
        TenantTicket.priority,
        TenantTicket.status,
    )


def get_ticket(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    required: bool = True,
    lock: bool = False,
) -> TenantTicket | None:
    """The ticket. With ``lock`` the row is locked until the end of the save, so a
    check of its status (merged, say) cannot be overtaken by a concurrent change."""
    statement = (
        select(TenantTicket)
        .where(TenantTicket.tenant_id == _tenant(scope), TenantTicket.id == ticket_id)
        .execution_options(populate_existing=True)
    )
    ticket = db.scalar(statement.with_for_update() if lock else statement)
    if ticket is None and required:
        raise NotFoundError("ticket was not found in the tenant")
    return ticket


def get_ticket_by_number(
    db: Session, *, scope: TenantScope, number: str, required: bool = True
) -> TenantTicket | None:
    ticket = db.scalar(
        select(TenantTicket).where(
            TenantTicket.tenant_id == _tenant(scope),
            TenantTicket.number == number.strip(),
        )
    )
    if ticket is None and required:
        raise NotFoundError("ticket was not found in the tenant")
    return ticket


def _load(
    db: Session, scope: TenantScope, ticket_id: UUID, *, lock: bool = False
) -> TenantTicket:
    ticket = get_ticket(db, scope=scope, ticket_id=ticket_id, lock=lock)
    assert ticket is not None
    return ticket


def _write_lines(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    actor: TicketActor,
    origin: str,
    reason: str | None,
    changes: Sequence[tuple[str, object, object]],
    at: datetime,
    version: int,
) -> None:
    """One line per field whose value changed, in the caller's transaction. All
    lines of one command share one time and one ticket version."""
    line = 0
    for field, old, new in changes:
        old_text, new_text = _text(old), _text(new)
        if old_text == new_text:
            continue
        line += 1
        db.add(
            TenantTicketChange(
                tenant_id=_tenant(scope),
                ticket_id=ticket_id,
                field=field,
                old_value=old_text,
                new_value=new_text,
                reason=reason,
                kind="change",
                effective_at=at,
                recorded_at=at,
                actor_kind=actor.kind,
                actor_id=actor.party_id,
                actor_email=actor.email,
                actor_code=actor.ref,
                origin=origin,
                ticket_version=version,
                line_no=line,
            )
        )
    db.flush()


def _apply(
    db: Session,
    *,
    scope: TenantScope,
    ticket: TenantTicket,
    expected_version: int,
    values: Mapping[str, object],
    actor: TicketActor,
    origin: str,
    reason: str | None,
    changes: Sequence[tuple[str, object, object]],
    at: datetime,
) -> TenantTicket:
    """Compare-and-set the row, then write its change lines."""
    if ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )
    result = db.execute(
        update(TenantTicket)
        .where(
            TenantTicket.tenant_id == _tenant(scope),
            TenantTicket.id == ticket.id,
            TenantTicket.version == expected_version,
        )
        .values(**values, version=expected_version + 1)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise StaleTicketVersion("ticket changed while it was being saved")
    _write_lines(
        db,
        scope=scope,
        ticket_id=ticket.id,
        actor=actor,
        origin=origin,
        reason=reason,
        changes=changes,
        at=at,
        version=expected_version + 1,
    )
    db.refresh(ticket)
    return ticket


# ── assignable people ───────────────────────────────────────────────────────


def _require_assignable(
    db: Session,
    scope: TenantScope,
    people: PeoplePort,
    check: AssignCheck,
) -> None:
    """Ask the application; the core reads no identity table."""
    if check.source not in SOURCES:
        raise BadRequestError("assignment source must be a person or a rule")
    if (check.source == "rule") != (check.actor.kind == "rule"):
        raise BadRequestError(
            "an assignment made by a rule is acted by a rule actor, and only so"
        )
    if check.team_id is not None and not people.can_team_be_assigned(db, scope, check):
        raise TicketNotAssignable("the application says this team cannot be assigned")
    if check.person_id is not None and not people.can_be_assigned(db, scope, check):
        raise TicketNotAssignable("the application says this person cannot be assigned")


# ── commands ────────────────────────────────────────────────────────────────


def _fingerprint_actor(actor: TicketActor) -> list[str | None]:
    out: list[str | None] = [actor.kind, _text(actor.party_id)]
    if actor.ref or actor.email:  # new parts stay out when empty
        out += [actor.ref, actor.email]
    return out


def _team_allowed(
    db: Session,
    scope: TenantScope,
    people: PeoplePort,
    actor: TicketActor,
    team_id: UUID,
    ticket_id: UUID | None,
) -> bool:
    """Ask the application whether a category's default team may be given; if it
    says no, the team is simply not filled in."""
    return bool(
        people.can_team_be_assigned(
            db,
            scope,
            AssignCheck(
                person_id=None,
                team_id=team_id,
                ticket_id=ticket_id,
                actor=actor,
                source="rule",  # a category fills it, whoever opened or edited
            ),
        )
    )


def _note_answer(
    db: Session,
    tenant_id: UUID,
    ticket_id: UUID,
    actor: TicketActor,
    is_internal: bool,
    at: datetime,
) -> None:
    """A requester's message starts the clock if it is not running; an answer a
    person of staff gives stops it. Notes and automatic replies do neither."""
    if is_internal:
        return
    asks = actor.kind in REQUESTER_KINDS
    if not asks and (actor.kind in TRUSTED_KINDS or under_a_rule()):
        return
    db.execute(
        update(TenantTicket)
        .where(TenantTicket.tenant_id == tenant_id, TenantTicket.id == ticket_id)
        .values(
            unanswered_since=func.coalesce(TenantTicket.unanswered_since, at)
            if asks
            else None
        )
    )


def _create_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    command: CreateTicket,
    key: str,
    number: Callable[[], str],
    people: PeoplePort,
    at: datetime,
    ports: TicketingPorts | None = None,
) -> TicketResult:
    """Create a ticket once per key; `number` is called only on first creation."""
    tenant_id = _tenant(scope)
    title = _title(command.title)
    tags = _tags(command.tags)
    if (
        command.opener_kind is not None
        and not actor.trusted
        and command.opener_kind != actor.kind
    ):
        raise BadRequestError("the opener kind must be the kind of the actor opening")
    body: dict[str, object] = {
        "actor": _fingerprint_actor(actor),
        "title": title,
        "description": command.description,
        "priority": (command.priority or Priority.MEDIUM).value,
        "channel": _text(command.channel),
        "requested_by_id": _text(command.requested_by_id),
        "assigned_to_id": _text(command.assigned_to_id),
        "due_at": _text(command.due_at),
        "tags": tags,
    }
    # New, optional parts join the fingerprint only when set, so a caller that
    # never sets them keeps the fingerprint it always had.
    for name in (
        "assigned_team_id",
        "requester_kind",
        "requester_email",
        "opener_kind",
        "contact_name",
        "contact_email",
        "contact_phone",
        "contact_address",
        "opened_at",
        "category_code",
        "description_internal",
    ):
        value = getattr(command, name)
        if value is not None:
            body[name] = _text(value)
    if command.assignment_source != "person":
        body["assignment_source"] = command.assignment_source
    if command.quiet:
        body["quiet"] = True
    if command.links:
        body["links"] = sorted(
            [x.kind, _text(x.ref_id), x.ref_text, x.label] for x in command.links
        )
    if command.people:
        body["people"] = sorted([p.role, str(p.person_id)] for p in command.people)
    fingerprint = fingerprint_of(body)

    declared_kinds = {k.code: k for k in (ports.link_kinds if ports else ())}
    declared_roles = set(ports.roles if ports else ())
    for link in command.links:
        if link.kind not in declared_kinds:
            raise BadRequestError(f"link kind {link.kind!r} is not declared")
        check_link(link)
    seen_links: set[tuple[str, object]] = set()
    for link in command.links:
        ref = (link.kind, link.ref_id if link.ref_id is not None else link.ref_text)
        if ref in seen_links:
            raise BadRequestError(f"link {link.kind!r} is given twice")
        seen_links.add(ref)
    for person in command.people:
        if person.role not in declared_roles:
            raise BadRequestError(f"role {person.role!r} is not declared")

    def operation(session: Session) -> Mapping[str, object]:
        if command.due_at is not None:
            _require_due_holder(session, scope, ports, quiet=command.quiet)
        if command.assigned_to_id is not None or command.assigned_team_id is not None:
            _require_assignable(
                session,
                scope,
                people,
                AssignCheck(
                    person_id=command.assigned_to_id,
                    team_id=command.assigned_team_id,
                    ticket_id=None,
                    actor=actor,
                    source=command.assignment_source,
                ),
            )
        category = None
        wanted = (command.category_code or "").strip()
        settings = read_settings(session, scope=scope)
        if wanted:
            category = categories.choose(session, scope, wanted)
            categories.require_links(
                session, scope, category.id, {link.kind for link in command.links}
            )
        elif settings.category_required == "always" or (
            settings.category_required == "requesters" and actor.kind in REQUESTER_KINDS
        ):
            raise BadRequestError("a category is required", refusal="category_required")
        priority = command.priority
        # what a requester asks for may be overruled by the category or a rule
        priority_source = "requester" if actor.kind in REQUESTER_KINDS else "chosen"
        team_id = command.assigned_team_id
        team_source = (
            "rule"
            if actor.kind in ("rule", "system") and team_id is not None
            else "chosen"
        )
        if priority is None:
            priority_source = "default"
        if category is not None:
            if category.default_priority and priority_source != "chosen":
                priority = Priority(category.default_priority)
                priority_source = "category"
            if (
                team_id is None
                and command.assigned_to_id is None
                and category.default_team_id is not None
                and _team_allowed(
                    session, scope, people, actor, category.default_team_id, None
                )
            ):
                team_id = category.default_team_id
                team_source = "category"
        priority = priority or Priority.MEDIUM
        reference = number().strip()
        if not reference or len(reference) > _MAX_NUMBER:
            raise BadRequestError(f"ticket number must be 1..{_MAX_NUMBER} characters")
        ticket = TenantTicket(
            id=uuid4(),
            tenant_id=tenant_id,
            number=reference,
            title=title,
            description=command.description,
            status=Status.NEW.value,
            priority=priority.value,
            channel=_text(command.channel) or settings.default_channel,
            requested_by_id=command.requested_by_id,
            assigned_to_id=command.assigned_to_id,
            assigned_team_id=team_id,
            category_id=category.id if category else None,
            quiet=command.quiet,
            priority_source=priority_source,
            team_source=team_source,
            assignee_source=(
                "rule"
                if command.assigned_to_id is not None
                and (command.assignment_source == "rule" or actor.kind == "system")
                else "person"
            ),
            description_internal=command.description_internal
            if command.description_internal is not None
            else settings.description_internal_default,
            tags=tags,
            opened_by_id=actor.party_id,
            requester_kind=command.requester_kind,
            customer_id=(
                command.requested_by_id
                if command.requester_kind == "customer"
                else None
            ),
            requester_email=command.requester_email,
            opener_kind=command.opener_kind or actor.kind,
            contact_name=command.contact_name,
            contact_email=command.contact_email,
            contact_phone=command.contact_phone,
            contact_address=command.contact_address,
            opened_at=command.opened_at,
            unanswered_since=command.opened_at or at,
            version=1,
        )
        session.add(ticket)
        session.flush()
        for link in command.links:
            if declared_kinds[link.kind].held_by == "module":
                session.add(
                    TicketLinkRow(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        ticket_id=ticket.id,
                        kind=link.kind,
                        ref_id=link.ref_id,
                        ref_text=link.ref_text,
                        label=link.label,
                    )
                )
        seen_people: set[tuple[str, UUID]] = set()
        for person in command.people:
            if (person.role, person.person_id) in seen_people:
                continue
            seen_people.add((person.role, person.person_id))
            session.add(
                TicketPerson(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    ticket_id=ticket.id,
                    person_id=person.person_id,
                    role=person.role,
                    source="rule" if actor.kind in ("rule", "system") else "person",
                    added_at=at,
                )
            )
        session.flush()
        _write_lines(
            session,
            scope=scope,
            ticket_id=ticket.id,
            actor=actor,
            origin="create",
            reason=None,
            at=at,
            version=1,
            changes=(
                ("title", None, ticket.title),
                ("description", None, ticket.description),
                ("status", None, ticket.status),
                ("priority", None, ticket.priority),
                ("channel", None, ticket.channel),
                ("assigned_to_id", None, ticket.assigned_to_id),
                ("assigned_team_id", None, ticket.assigned_team_id),
                ("category", None, category.code if category else None),
                ("due_at", None, command.due_at),
                ("tags", None, ticket.tags),
            ),
        )
        return {"ticket_id": str(ticket.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=_CREATE_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )
    ticket = _load(db, scope, UUID(str(outcome.result["ticket_id"])))
    return TicketResult(ticket, outcome.replayed)


def _update_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    expected_version: int,
    changes: TicketEdit,
    at: datetime,
    reason: str | None = None,
    people: PeoplePort | None = None,
) -> TenantTicket:
    """Change title, description, priority, channel, due date, tags or category."""
    ticket = _load(db, scope, ticket_id)
    note = _clean_reason(reason)
    values: dict[str, object] = {}
    lines: list[tuple[str, object, object]] = []

    def stage(field: str, new: object, old: object) -> None:
        if _text(new) != _text(old):
            values[field] = new
            lines.append((field, old, new))

    if changes.title is not UNSET:
        stage("title", _title(changes.title), ticket.title)  # type: ignore[arg-type]
    if changes.description is not UNSET:
        stage("description", changes.description, ticket.description)
    if changes.priority is not UNSET:
        by_rule = actor.kind == "rule"
        if (
            by_rule
            and not changes.replace_chosen
            and ticket.priority_source == "chosen"
            and changes.priority.value != ticket.priority  # type: ignore[union-attr]
        ):
            raise ChosenByPerson("staff chose this priority; the rule leaves it")
        stage("priority", changes.priority.value, ticket.priority)  # type: ignore[union-attr]
        # A rule's choice is never recorded as a person's.
        if not by_rule and ticket.priority_source != "chosen":
            # Choosing the value already shown is a choice too.
            values["priority_source"] = "chosen"
            lines.append(("priority_source", ticket.priority_source, "chosen"))
    if changes.channel is not UNSET:
        stage("channel", _text(changes.channel), ticket.channel)
    if changes.due_at is not UNSET:
        held = due_dates(db, scope, [ticket.id]).get(ticket.id)
        if _text(changes.due_at) != _text(held):
            _require_due_holder(db, scope, ticketing_ports(), quiet=ticket.quiet)
            lines.append(("due_at", held, changes.due_at))  # the clock keeps it
    if changes.tags is not UNSET:
        stage("tags", _tags(changes.tags), ticket.tags)  # type: ignore[arg-type]
    if changes.category_code is not UNSET:
        wanted = (changes.category_code or "").strip() or None
        old_code = (
            categories.codes_of(db, scope, [ticket.category_id]).get(ticket.category_id)
            if ticket.category_id
            else None
        )
        if wanted is None:
            settings = read_settings(db, scope=scope)
            if settings.category_required == "always":
                raise BadRequestError(
                    "a category is required", refusal="category_required"
                )
            if ticket.category_id is not None:
                values["category_id"] = None
                lines.append(("category", old_code, None))
        elif wanted.lower() != (old_code or ""):
            chosen = categories.choose(db, scope, wanted, current_id=ticket.category_id)
            values["category_id"] = chosen.id
            lines.append(("category", old_code, chosen.code))
            # The team follows the category only if nobody chose it, never over a
            # person's assignment, and only if the application allows the team.
            if ticket.assigned_to_id is None and (
                ticket.assigned_team_id is None or ticket.team_source == "category"
            ):
                follow = chosen.default_team_id
                if follow is None and ticket.team_source == "category":
                    values["assigned_team_id"] = None
                    values["team_source"] = "chosen"
                    lines.append(("assigned_team_id", ticket.assigned_team_id, None))
                elif (
                    follow is not None
                    and follow != ticket.assigned_team_id
                    and people is not None
                    and _team_allowed(db, scope, people, actor, follow, ticket.id)
                ):
                    values["assigned_team_id"] = follow
                    values["team_source"] = "category"
                    lines.append(("assigned_team_id", ticket.assigned_team_id, follow))
            # The priority follows the category only if no person chose it.
            if changes.priority is UNSET and (
                ticket.priority_source in ("category", "default")
                # a requester's choice gives way only to a category that has one
                or (ticket.priority_source == "requester" and chosen.default_priority)
            ):
                if chosen.default_priority:
                    target, source = chosen.default_priority, "category"
                else:
                    target, source = Priority.MEDIUM.value, "default"
                stage("priority", target, ticket.priority)
                if source != ticket.priority_source:
                    values["priority_source"] = source
    if not values and not lines:
        if ticket.version != expected_version:
            raise StaleTicketVersion(
                f"ticket is at version {ticket.version}, not {expected_version}"
            )
        return ticket
    return _apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=expected_version,
        values=values,
        actor=actor,
        origin="update",
        reason=note,
        changes=lines,
        at=at,
    )


def _transition_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    expected_version: int,
    target: Status,
    at: datetime,
    reason: str | None = None,
    resolution: str | None = None,
    allow_merged: bool = False,
    extra_lines: Sequence[tuple[str, object, object]] = (),
) -> TenantTicket:
    """Move the ticket along an allowed edge; `reason` is a registered code.

    A new reason on the status the ticket is already in is a real change: it is
    saved, versioned and told to the observers, not answered with a silent
    success."""
    if not isinstance(target, Status):
        raise TypeError("target must be a Status")
    if target is Status.MERGED and not allow_merged:
        raise BadRequestError("merging is its own command: use merge")
    ticket = _load(db, scope, ticket_id)
    if ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )
    current = Status(ticket.status)
    check_transition(current, target)  # raises TransitionError
    if current is not target and target is not Status.MERGED:
        if target.value in read_settings(db, scope=scope).disabled_statuses:
            raise BadRequestError(
                f"the status {target.value!r} is not in use", refusal="status_unused"
            )
    code = resolve_reason(db, scope, reason, target)
    if current is target:
        if code is None or code == ticket.status_reason:
            return ticket
        return _apply(
            db,
            scope=scope,
            ticket=ticket,
            expected_version=expected_version,
            values={"status_reason": code},
            actor=actor,
            origin="transition",
            reason=code,
            changes=(("status_reason", ticket.status_reason, code),),
            at=at,
        )

    now = at
    resolved_at = ticket.resolved_at
    closed_at = ticket.closed_at
    cls = target.lifecycle_class
    if cls is LifecycleClass.RESOLVED:
        resolved_at, closed_at = now, None
    elif cls in (LifecycleClass.CLOSED, LifecycleClass.CANCELLED):
        closed_at = now
    else:  # reopened, or an ordinary working or waiting status
        resolved_at, closed_at = None, None
    values: dict[str, object] = {
        "status": target.value,
        "status_reason": code,
        "resolved_at": resolved_at,
        "closed_at": closed_at,
    }
    # The ticket's own round: finishing it from work or waiting counts once;
    # resolved -> closed (a confirmation, a timer) is the same round.
    if (
        target is not Status.MERGED
        and cls
        in (
            LifecycleClass.RESOLVED,
            LifecycleClass.CLOSED,
        )
        and (current.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING))
    ):
        values["close_count"] = ticket.close_count + 1
    lines: list[tuple[str, object, object]] = [
        ("status", ticket.status, target.value),
        ("status_reason", ticket.status_reason, code),
        *extra_lines,
    ]
    if resolution is not None and resolution.strip():
        values["resolution_text"] = resolution.strip()
        lines.append(("resolution_text", ticket.resolution_text, resolution.strip()))
    facts.moved(db, ticket, target, actor, at)
    return _apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=expected_version,
        values=values,
        actor=actor,
        origin="transition",
        reason=code,
        changes=lines,
        at=at,
    )


def _assign_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    expected_version: int,
    assignee_id: UUID | None,
    people: PeoplePort,
    at: datetime,
    team_id: UUID | _Unset | None = UNSET,
    source: str = "person",
    replace_chosen: bool = False,
) -> TenantTicket:
    """Give the ticket to a person and/or a team, or clear them with None. A
    team left as UNSET stays as it is. ``source`` says who chose: a person or a
    rule (and only a rule actor may say rule)."""
    return _assign(
        db,
        scope=scope,
        actor=actor,
        ticket_id=ticket_id,
        expected_version=expected_version,
        assignee_id=assignee_id,
        team_id=team_id,
        people=people,
        origin="assign" if source == "person" else "assign_rule",
        only_if_free=False,
        source=source,
        at=at,
        replace_chosen=replace_chosen,
    )


def _take_ticket(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    expected_version: int,
    people: PeoplePort,
    at: datetime,
) -> TenantTicket:
    """The acting staff member takes a ticket nobody else holds."""
    if actor.kind != "staff" or actor.party_id is None:
        raise BadRequestError("only staff can take a ticket", refusal="staff_take")
    return _assign(
        db,
        scope=scope,
        actor=actor,
        ticket_id=ticket_id,
        expected_version=expected_version,
        assignee_id=actor.party_id,
        team_id=UNSET,
        people=people,
        origin="take",
        only_if_free=True,
        source="person",
        at=at,
    )


def _assign(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    expected_version: int,
    assignee_id: UUID | None,
    team_id: UUID | _Unset | None,
    people: PeoplePort,
    origin: str,
    only_if_free: bool,
    source: str,
    at: datetime,
    replace_chosen: bool = False,
) -> TenantTicket:
    ticket = _load(db, scope, ticket_id)
    if ticket.version != expected_version:
        raise StaleTicketVersion(
            f"ticket is at version {ticket.version}, not {expected_version}"
        )
    if only_if_free and ticket.assigned_to_id not in (None, assignee_id):
        raise ConflictError(
            "ticket is already assigned to someone else", refusal="taken"
        )
    new_team = ticket.assigned_team_id if isinstance(team_id, _Unset) else team_id
    automated = actor.kind in ("rule", "system")
    facts.handed_on(db, ticket, assignee_id, at)
    if ticket.assigned_to_id == assignee_id and ticket.assigned_team_id == new_team:
        confirm: dict[str, object] = {}
        lines: list[tuple[str, object, object]] = []
        if (
            assignee_id is not None
            and not automated
            and ticket.assignee_source == "rule"
        ):
            confirm["assignee_source"] = "person"  # a person confirming a rule's pick
            lines.append(("assignee_source", "rule", "person"))
        if new_team is not None and not automated and ticket.team_source == "rule":
            confirm["team_source"] = "chosen"
            lines.append(("team_source", "rule", "chosen"))
        if confirm:
            return _apply(
                db,
                scope=scope,
                ticket=ticket,
                expected_version=expected_version,
                values=confirm,
                actor=actor,
                origin=origin,
                reason=None,
                changes=tuple(lines),
                at=at,
            )
        return ticket
    if ticket.assigned_to_id is not None and ticket.assigned_to_id != assignee_id:
        refuse_rule_over_person(actor, ticket.assignee_source, replace=replace_chosen)
    if (
        ticket.assigned_team_id is not None
        and new_team != ticket.assigned_team_id
        and ticket.team_source == "chosen"
    ):
        refuse_rule_over_person(actor, "person", replace=replace_chosen)
    # Ask the application only about what is CHANGING: clearing or changing the
    # person must not re-check a team that stays, and the reverse.
    person_changes = assignee_id is not None and assignee_id != ticket.assigned_to_id
    team_changes = new_team is not None and new_team != ticket.assigned_team_id
    if person_changes or team_changes:
        _require_assignable(
            db,
            scope,
            people,
            AssignCheck(
                person_id=assignee_id if person_changes else None,
                team_id=new_team if team_changes else None,
                ticket_id=ticket.id,
                actor=actor,
                source=source,  # type: ignore[arg-type]
            ),
        )
    values: dict[str, object] = {
        "assigned_to_id": assignee_id,
        "assigned_team_id": new_team,
    }
    if new_team != ticket.assigned_team_id:
        values["team_source"] = "rule" if automated else "chosen"
    if assignee_id != ticket.assigned_to_id:
        values["assignee_source"] = (
            "rule" if automated and assignee_id is not None else "person"
        )
    return _apply(
        db,
        scope=scope,
        ticket=ticket,
        expected_version=expected_version,
        values=values,
        actor=actor,
        origin=origin,
        reason=None,
        changes=(
            ("assigned_to_id", ticket.assigned_to_id, assignee_id),
            ("assigned_team_id", ticket.assigned_team_id, new_team),
        ),
        at=at,
    )


def _reply_extras(
    mentions: Sequence[MentionTarget], file_refs: Sequence[FileRef]
) -> dict[str, object]:
    """The mentions and files of a reply as sorted, comparable lists."""
    extra: dict[str, object] = {}
    if mentions:
        extra["mentions"] = sorted(
            f"{'p' if m.person_id else 't'}:{m.person_id or m.team_id}"
            for m in mentions
        )
    if file_refs:
        extra["files"] = sorted(str(f.file_id) for f in file_refs)
    return extra


def _add_comment(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    ticket_id: UUID,
    body: str,
    is_internal: bool,
    key: str,
    at: datetime,
    mentions: Sequence[MentionTarget] = (),
    file_refs: Sequence[FileRef] = (),
) -> CommentResult:
    """Add a reply or internal note once per key. Stored only; nothing is sent.

    The mentions and attached files are part of the request: the same key with
    different ones is refused, not replayed."""
    tenant_id = _tenant(scope)
    text = body.strip()
    if not text:
        raise BadRequestError("comment must not be empty", refusal="message_empty")
    if len(text) > _MAX_BODY:
        raise BadRequestError(
            f"comment must be at most {_MAX_BODY} characters", refusal="message_long"
        )
    if is_internal and actor.kind in REQUESTER_KINDS:
        raise BadRequestError("a requester cannot write an internal note")
    held = _load(db, scope, ticket_id, lock=True)
    fingerprint = fingerprint_of(
        {
            "actor": _fingerprint_actor(actor),
            "ticket_id": str(ticket_id),
            "body": text,
            "is_internal": bool(is_internal),
            # Joined only when given, so a plain reply keeps its fingerprint.
            **_reply_extras(mentions, file_refs),
        }
    )

    def operation(session: Session) -> Mapping[str, object]:
        comment = TenantTicketComment(
            id=uuid4(),
            tenant_id=tenant_id,
            ticket_id=ticket_id,
            body=text,
            is_internal=bool(is_internal),
            author_id=actor.party_id,
            author_kind=actor.kind,
            author_email=actor.email,
            author_code=actor.ref,
            # The command's one time, not the transaction's `now()`: two replies
            # in one transaction keep their order.
            created_at=at,
        )
        session.add(comment)
        _note_answer(session, tenant_id, ticket_id, actor, is_internal, at)
        if not is_internal:
            facts.answered(session, held, actor, at)
        session.flush()
        return {"comment_id": str(comment.id)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope=_COMMENT_SCOPE,
        key=key,
        operation=operation,
        fingerprint=fingerprint,
    )
    comment = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant_id,
            TenantTicketComment.id == UUID(str(outcome.result["comment_id"])),
        )
    )
    if (
        comment is None
    ):  # pragma: no cover - the ledger row and the comment commit together
        raise NotFoundError("comment was not found in the tenant")
    return CommentResult(comment, outcome.replayed)


# ── reads ───────────────────────────────────────────────────────────────────


def _filtered(
    tenant_id: UUID, filters: TicketFilter | None
) -> Select[tuple[TenantTicket]]:
    statement = select(TenantTicket).where(TenantTicket.tenant_id == tenant_id)
    if filters is None:
        return statement
    if filters.category_code:
        parent = (
            select(TicketCategory.id)
            .where(
                TicketCategory.tenant_id == tenant_id,
                TicketCategory.code == filters.category_code,
            )
            .scalar_subquery()
        )
        wanted = select(TicketCategory.id).where(
            TicketCategory.tenant_id == tenant_id,
            or_(TicketCategory.id == parent, TicketCategory.parent_id == parent),
        )
        statement = statement.where(TenantTicket.category_id.in_(wanted))
    if filters.team_id is not None:
        statement = statement.where(TenantTicket.assigned_team_id == filters.team_id)
    if filters.team_ids is not None:
        statement = statement.where(
            TenantTicket.assigned_team_id.in_(sorted(filters.team_ids, key=str))
        )
    if filters.due_before is not None:
        holder = ticketing_ports().due
        if holder is None:
            raise BadRequestError("due dates are not kept here")
        wanted_due = holder.due_before(TenantScope(tenant_id), filters.due_before)
        statement = statement.where(cast(TenantTicket.id, String).in_(wanted_due))
    if filters.assigned_to_id is not None and filters.unassigned:
        raise BadRequestError("assigned_to_id and unassigned cannot both be set")
    if filters.statuses is not None:
        statement = statement.where(
            TenantTicket.status.in_(sorted(s.value for s in filters.statuses))
        )
    if filters.open_only:
        open_values = sorted(s.value for s in Status if is_open(s))
        statement = statement.where(TenantTicket.status.in_(open_values))
    if filters.priorities is not None:
        statement = statement.where(
            TenantTicket.priority.in_(sorted(p.value for p in filters.priorities))
        )
    if filters.assigned_to_id is not None:
        statement = statement.where(
            TenantTicket.assigned_to_id == filters.assigned_to_id
        )
    if filters.unassigned:
        statement = statement.where(TenantTicket.assigned_to_id.is_(None))
    if filters.text and filters.text.strip():
        like = f"%{escape_like(filters.text.strip())}%"
        statement = statement.where(
            or_(
                TenantTicket.number.ilike(like, escape="\\"),
                TenantTicket.title.ilike(like, escape="\\"),
            )
        )
    if filters.ids is not None:
        statement = statement.where(TenantTicket.id.in_(filters.ids))
    if filters.person_role is not None:
        role, person_id = filters.person_role
        statement = statement.where(
            select(TicketPerson.id)
            .where(
                TicketPerson.tenant_id == tenant_id,
                TicketPerson.ticket_id == TenantTicket.id,
                TicketPerson.role == role,
                TicketPerson.person_id == person_id,
                TicketPerson.left_at.is_(None),
            )
            .exists()
        )
    if filters.reopened is not None:
        # Reopened: finished at least once and working or waiting again.
        working = sorted(
            s.value
            for s in Status
            if s.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING)
        )
        reopened = (TenantTicket.close_count > 0) & TenantTicket.status.in_(working)
        statement = statement.where(reopened if filters.reopened else ~reopened)
    if filters.has_relation is not None:
        related = (
            select(TicketRelation.id)
            .where(
                TicketRelation.tenant_id == tenant_id,
                or_(
                    TicketRelation.ticket_id == TenantTicket.id,
                    TicketRelation.other_id == TenantTicket.id,
                ),
            )
            .exists()
        )
        statement = statement.where(related if filters.has_relation else ~related)
    if filters.link is not None:
        link = filters.link
        if (link.ref_id is None) == (link.ref_text is None):
            raise BadRequestError("a link filter names exactly one of id or text")
        try:
            declared = {k.code: k for k in ticketing_ports().link_kinds}
        except TicketingPortsNotInstalled:
            declared = {}
        if link.kind in declared and declared[link.kind].held_by != "module":
            raise BadRequestError(
                f"links of kind {link.kind!r} are held by the application; "
                "filter them there"
            )
        clause = [
            TicketLinkRow.tenant_id == tenant_id,
            TicketLinkRow.ticket_id == TenantTicket.id,
            TicketLinkRow.kind == link.kind,
        ]
        clause.append(
            TicketLinkRow.ref_id == link.ref_id
            if link.ref_id is not None
            else TicketLinkRow.ref_text == link.ref_text
        )
        statement = statement.where(select(TicketLinkRow.id).where(*clause).exists())
    return statement


def list_tickets(
    db: Session,
    *,
    scope: TenantScope,
    filters: TicketFilter | None = None,
    sort: str = "created_at",
    descending: bool = True,
    limit: int = 25,
    offset: int = 0,
) -> list[TenantTicket]:
    """One page, ordered by the sort key and then `id`."""
    key = _SORTS.get(sort)
    if key is None:
        raise BadRequestError(f"cannot sort by {sort!r}")
    if limit < 1 or offset < 0:
        raise BadRequestError("limit must be positive and offset not negative")
    order = key.desc() if descending else key.asc()
    tie = TenantTicket.id.desc() if descending else TenantTicket.id.asc()
    return list(
        db.scalars(
            _filtered(_tenant(scope), filters)
            .order_by(order, tie)
            .limit(min(limit, 200))
            .offset(offset)
        ).all()
    )


def list_ticket_rows(
    db: Session,
    *,
    scope: TenantScope,
    filters: TicketFilter | None = None,
    sort: str = "created_at",
    descending: bool = True,
    limit: int,
) -> list[TenantTicket]:
    """Every ticket the filter selects, in the sort, ignoring the page, at most
    ``limit`` (export reads this; ``list_tickets`` is the capped page)."""
    key = _SORTS.get(sort)
    if key is None:
        raise BadRequestError(f"cannot sort by {sort!r}")
    if limit < 1:
        raise BadRequestError("limit must be positive")
    order = key.desc() if descending else key.asc()
    tie = TenantTicket.id.desc() if descending else TenantTicket.id.asc()
    return list(
        db.scalars(
            _filtered(_tenant(scope), filters).order_by(order, tie).limit(limit)
        ).all()
    )


def list_ticket_ids(
    db: Session,
    *,
    scope: TenantScope,
    filters: TicketFilter | None = None,
    limit: int,
) -> list[str]:
    """The ids of the selected tickets in id order, at most ``limit``."""
    if limit < 1:
        raise BadRequestError("limit must be positive")
    sub = _filtered(_tenant(scope), filters).subquery()
    return [
        str(i)
        for i in db.scalars(select(sub.c.id).order_by(sub.c.id).limit(limit)).all()
    ]


def count_tickets(
    db: Session, *, scope: TenantScope, filters: TicketFilter | None = None
) -> int:
    sub = _filtered(_tenant(scope), filters).subquery()
    return int(db.scalar(select(func.count()).select_from(sub)) or 0)


def tickets_by_id(
    db: Session, *, scope: TenantScope, ids: Sequence[UUID]
) -> dict[UUID, TenantTicket]:
    if not ids:
        return {}
    rows = db.scalars(
        select(TenantTicket).where(
            TenantTicket.tenant_id == _tenant(scope), TenantTicket.id.in_(list(ids))
        )
    ).all()
    return {row.id: row for row in rows}


def list_comments(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    include_internal: bool,
    include_removed: bool = False,
) -> list[TenantTicketComment]:
    """Oldest first. Internal notes only when `include_internal` is True.

    Removed comments are left out unless `include_removed` is True: a removed
    comment must never reach a customer, so the default is the safe one."""
    statement = select(TenantTicketComment).where(
        TenantTicketComment.tenant_id == _tenant(scope),
        TenantTicketComment.ticket_id == ticket_id,
    )
    if not include_removed:
        statement = statement.where(TenantTicketComment.deleted_at.is_(None))
    if not include_internal:
        statement = statement.where(TenantTicketComment.is_internal.is_(False))
    return list(
        db.scalars(
            statement.order_by(
                TenantTicketComment.created_at.asc(), TenantTicketComment.id.asc()
            )
        ).all()
    )


def list_ticket_changes(
    db: Session, *, scope: TenantScope, ticket_id: UUID
) -> list[TenantTicketChange]:
    """The history, oldest first."""
    return list(
        db.scalars(
            select(TenantTicketChange)
            .where(
                TenantTicketChange.tenant_id == _tenant(scope),
                TenantTicketChange.ticket_id == ticket_id,
            )
            .order_by(
                TenantTicketChange.effective_at.asc(),
                TenantTicketChange.ticket_version.asc().nulls_last(),
                TenantTicketChange.line_no.asc().nulls_last(),
                TenantTicketChange.item_kind.asc().nulls_first(),
                TenantTicketChange.item_id.asc().nulls_first(),
                TenantTicketChange.id.asc(),
            )
        ).all()
    )


__all__ = [
    "CommentResult",
    "TicketResult",
    "count_tickets",
    "get_ticket",
    "get_ticket_by_number",
    "list_comments",
    "list_ticket_changes",
    "list_tickets",
    "tickets_by_id",
]
