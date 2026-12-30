"""Taking tickets in from elsewhere: original ids and dates, silent.

Every function runs in the CALLER's save (flush only, never commit or open a
savepoint) and takes ``scope`` as a keyword.

What an import keeps and refuses:

* The record's own ids and dates are stored as given (ticket, comment, change,
  confirmation, relation). Nothing is renumbered or re-dated.
* Silent: no observer, no event, no audit line, no first-response signal, no
  number drawn from the application, no clock, rule or notice. The actor is
  ``import``.
* An author, requester or actor the record does not name stays unnamed. A
  missing author kind is not turned into staff; nothing is looked up or guessed.
* A rerun is harmless: a record that is already there changes nothing and
  returns the same id; ``ImportBatch`` says whether it was identical
  (``already``) or whether the source has since changed (``differs``, with the
  names of the fields). The same id with other identity (another ticket,
  another number) is refused, never overwritten.
* A record that cannot be taken is refused with a NAMED code (``ImportRefused``)
  before anything is written, so the caller's save is still clean and the batch
  can go on. ``ImportBatch`` counts what was added, what was already there and
  each refusal code.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TypeVar
from uuid import UUID, uuid5

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_ticketing.contracts import (
    CONFIRMATION_STATES,
    ImportChange,
    ImportComment,
    ImportConfirmation,
    ImportMention,
    ImportRelation,
    ImportTicket,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketCategory,
    TicketConfirmation,
    TicketLinkRow,
    TicketMention,
    TicketPerson,
    TicketRelation,
)
from dotmac_ticketing.ports import ticketing_ports
from dotmac_ticketing.vocabulary import UnknownReasonError, validate_reason

ORIGIN = "import"
_MAX_TITLE = 255
_MAX_NUMBER = 50
_MAX_FIELD = 40

#: The refusal codes, for a report and for tests. Never free text.
REFUSALS: tuple[str, ...] = (
    "bad_time",
    "bad_title",
    "no_number",
    "bad_number",
    "bad_body",
    "bad_field",
    "bad_length",
    "bad_reason",
    "bad_role",
    "bad_link",
    "bad_state",
    "bad_close_count",
    "bad_relation",
    "id_taken",
    "number_taken",
    "digest_taken",
    "unknown_ticket",
    "unknown_comment",
    "unknown_category",
    "unknown_link_kind",
    "second_open_round",
    "no_order",
    "double_order",
)

CONFIRMATION_VIAS = frozenset({"staff", "customer", "link", "timer"})

ADDED, ALREADY, DIFFERS = "added", "already", "differs"
Outcome = tuple[object, str, tuple[str, ...]]


class ImportRefused(BadRequestError):
    """One record cannot be taken. ``code`` is one of ``REFUSALS``; the message
    holds ids and field names, never the record's text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _aware(value: datetime | None, name: str) -> None:
    if value is not None and value.tzinfo is None:
        raise ImportRefused("bad_time", f"{name} must carry a time zone")


def _fits(record_id: object, name: str, value: str | None, limit: int) -> None:
    """The text is not longer than its column, so the save cannot fail on it."""
    if value is not None and len(value) > limit:
        raise ImportRefused("bad_length", f"{name} of {record_id} is over {limit}")


def _ticket_exists(db: Session, scope: TenantScope, ticket_id: UUID) -> TenantTicket:
    ticket = db.scalar(
        select(TenantTicket).where(
            TenantTicket.tenant_id == scope.tenant_id, TenantTicket.id == ticket_id
        )
    )
    if ticket is None:
        raise ImportRefused("unknown_ticket", f"ticket {ticket_id} is not imported")
    return ticket


def _scope(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _stored_people(db: Session, tenant: UUID, ticket_id: UUID) -> set[tuple]:
    return {
        (p.person_id, p.role)
        for p in db.scalars(
            select(TicketPerson).where(
                TicketPerson.tenant_id == tenant,
                TicketPerson.ticket_id == ticket_id,
                TicketPerson.left_at.is_(None),
            )
        )
    }


def _stored_links(db: Session, tenant: UUID, ticket_id: UUID) -> set[tuple]:
    return {
        (k.kind, k.ref_id or k.ref_text)
        for k in db.scalars(
            select(TicketLinkRow).where(
                TicketLinkRow.tenant_id == tenant,
                TicketLinkRow.ticket_id == ticket_id,
            )
        )
    }


_INT32 = 2**31 - 1


def _scan(record: object, record_id: object) -> None:
    """Refuse, by name, what no column can hold: a NUL character in any text and
    a whole number past the column's range. Looks into nested records too."""
    import dataclasses

    stack: list[object] = [record]
    while stack:
        item = stack.pop()
        if dataclasses.is_dataclass(item) and not isinstance(item, type):
            stack.extend(getattr(item, f.name) for f in dataclasses.fields(item))
        elif isinstance(item, str):
            if "\x00" in item:
                raise ImportRefused("bad_field", f"{record_id} holds a NUL character")
        elif isinstance(item, bool):
            continue
        elif isinstance(item, int):
            if not -_INT32 - 1 <= item <= _INT32:
                raise ImportRefused("bad_field", f"{record_id} holds a number too big")
        elif isinstance(item, tuple | list | set | frozenset):
            stack.extend(item)


def _differing(pairs: Sequence[tuple[str, object, object]]) -> tuple[str, ...]:
    """Names of the fields whose stored value is not the record's."""
    return tuple(name for name, stored, given in pairs if stored != given)


def _outcome(record_id: object, fields: tuple[str, ...]) -> Outcome:
    return (record_id, DIFFERS if fields else ALREADY, fields)


# ── the records, each answering (id, state, differing fields) ───────────────


def _move_due(
    db: Session, scope: TenantScope, row: TenantTicket, r: ImportTicket
) -> None:
    """A later import that changes the due date moves the clock. The column is
    what the source last said, so a date a person has moved since is kept while
    the source still says the old one."""
    if row.due_at == r.due_at or row.quiet:
        return
    holder = ticketing_ports().due
    if holder is None or not holder.can_hold(db, scope):
        return
    row.due_at = r.due_at
    flag_modified(row, "updated_at")  # the source's own change time stays
    db.flush()
    holder.move_due(db, scope, row.id, r.due_at, datetime.now(UTC))


def _ticket(db: Session, scope: TenantScope, r: ImportTicket) -> Outcome:
    tenant = _scope(scope)
    _scan(r, f"ticket {r.id}")
    for name in (
        "created_at",
        "updated_at",
        "due_at",
        "resolved_at",
        "closed_at",
        "opened_at",
    ):
        _aware(getattr(r, name), name)
    title = (r.title or "").strip()
    if not title or len(title) > _MAX_TITLE:
        raise ImportRefused("bad_title", f"ticket {r.id} has no usable title")
    if r.number is None or not r.number.strip():
        raise ImportRefused("no_number", f"ticket {r.id} has no number")
    number = r.number.strip()
    if len(number) > _MAX_NUMBER:
        raise ImportRefused("bad_number", f"number of ticket {r.id} is over 50")
    for name, value, limit in (
        ("requester_kind", r.requester_kind, 16),
        ("requester_email", r.requester_email, 320),
        ("contact_name", r.contact_name, 200),
        ("contact_email", r.contact_email, 320),
        ("contact_phone", r.contact_phone, 60),
        ("opener_kind", r.opener_kind, 16),
        ("status_reason", r.status_reason, 64),
    ):
        _fits(r.id, name, value, limit)
    if r.close_count is not None and r.close_count < 0:
        raise ImportRefused(
            "bad_close_count", f"close count of ticket {r.id} is negative"
        )
    try:
        reason = validate_reason(r.status_reason, r.status)
    except UnknownReasonError:
        raise ImportRefused(
            "bad_reason", f"ticket {r.id} has a status reason that is not declared"
        ) from None
    for person in r.people:
        role = (person.role or "").strip()
        if not role or len(role) > 40:
            raise ImportRefused("bad_role", f"ticket {r.id} has an unusable role")
    kinds = {k.code: k for k in ticketing_ports().link_kinds} if r.links else {}
    module_links = []
    for link in r.links:
        kind = kinds.get(link.kind)
        if kind is None:
            raise ImportRefused(
                "unknown_link_kind", f"ticket {r.id} has a link of an undeclared kind"
            )
        if len(link.ref_text or "") > 180 or len(link.label or "") > 200:
            raise ImportRefused(
                "bad_link", f"ticket {r.id} has a link that is too long"
            )
        if kind.held_by == "module":
            module_links.append(link)
    category_id: UUID | None = None
    if r.category_code is not None:
        category_id = db.scalar(
            select(TicketCategory.id).where(
                TicketCategory.tenant_id == tenant,
                func.lower(TicketCategory.code) == r.category_code.strip().lower(),
            )
        )
        if category_id is None:
            raise ImportRefused(
                "unknown_category", f"ticket {r.id} names a category that is not set up"
            )
    finished = r.status in (Status.RESOLVED, Status.CLOSED)
    finishes = r.close_count if r.close_count is not None else int(finished)
    if finished and finishes < 1:
        raise ImportRefused(
            "bad_close_count", f"ticket {r.id} is finished but has no finished round"
        )
    existing = db.scalar(
        select(TenantTicket).where(
            TenantTicket.tenant_id == tenant, TenantTicket.id == r.id
        )
    )
    if existing is not None:
        if existing.number != number:
            raise ImportRefused("id_taken", f"id {r.id} belongs to another ticket")
        _move_due(db, scope, existing, r)
        return _outcome(
            existing.id,
            _differing(
                [
                    ("title", existing.title, title),
                    ("description", existing.description, r.description),
                    ("status", existing.status, r.status.value),
                    ("status_reason", existing.status_reason, reason),
                    ("priority", existing.priority, r.priority.value),
                    (
                        "channel",
                        existing.channel,
                        r.channel.value if r.channel else None,
                    ),
                    ("category", existing.category_id, category_id),
                    ("requested_by_id", existing.requested_by_id, r.requested_by_id),
                    ("requester_kind", existing.requester_kind, r.requester_kind),
                    ("requester_email", existing.requester_email, r.requester_email),
                    ("assigned_to_id", existing.assigned_to_id, r.assigned_to_id),
                    ("assigned_team_id", existing.assigned_team_id, r.assigned_team_id),
                    ("due_at", existing.due_at, r.due_at),
                    ("resolved_at", existing.resolved_at, r.resolved_at),
                    ("closed_at", existing.closed_at, r.closed_at),
                    ("contact_name", existing.contact_name, r.contact_name),
                    ("contact_email", existing.contact_email, r.contact_email),
                    ("contact_phone", existing.contact_phone, r.contact_phone),
                    ("contact_address", existing.contact_address, r.contact_address),
                    ("resolution_text", existing.resolution_text, r.resolution_text),
                    ("close_count", existing.close_count, finishes),
                    ("created_at", existing.created_at, r.created_at),
                ]
                # a ticket the new system has changed has its own updated_at
                + (
                    []
                    if existing.version != 1
                    else [("updated_at", existing.updated_at, r.updated_at)]
                )
                + [
                    ("opened_at", existing.opened_at, r.opened_at),
                    ("opener_kind", existing.opener_kind, r.opener_kind or ORIGIN),
                    ("opened_by_id", existing.opened_by_id, r.opened_by_id),
                    (
                        "tags",
                        sorted(existing.tags or ()),
                        sorted(r.tags or ()),
                    ),
                    (
                        "people",
                        _stored_people(db, tenant, existing.id),
                        {(p.person_id, p.role) for p in r.people},
                    ),
                    (
                        "links",
                        _stored_links(db, tenant, existing.id),
                        {(k.kind, k.ref_id or k.ref_text) for k in module_links},
                    ),
                ]
                + (
                    [
                        (
                            "description_internal",
                            existing.description_internal,
                            r.description_internal,
                        )
                    ]
                    if r.description_internal is not None
                    else []
                )
            ),
        )
    if db.scalar(
        select(TenantTicket.id).where(
            TenantTicket.tenant_id == tenant, TenantTicket.number == number
        )
    ):
        raise ImportRefused("number_taken", f"number of ticket {r.id} is in use")
    extra = (
        {"description_internal": r.description_internal}
        if r.description_internal is not None
        else {}
    )
    ticket = TenantTicket(
        id=r.id,
        tenant_id=tenant,
        number=number,
        title=title,
        description=r.description,
        status=r.status.value,
        status_reason=reason,
        priority=r.priority.value,
        channel=r.channel.value if r.channel is not None else None,
        requested_by_id=r.requested_by_id,
        requester_kind=r.requester_kind,
        customer_id=r.requested_by_id if r.requester_kind == "customer" else None,
        requester_email=r.requester_email,
        assigned_to_id=r.assigned_to_id,
        assigned_team_id=r.assigned_team_id,
        due_at=r.due_at,
        resolved_at=r.resolved_at,
        closed_at=r.closed_at,
        tags=list(r.tags) if r.tags is not None else None,
        opener_kind=r.opener_kind or ORIGIN,
        opened_by_id=r.opened_by_id,
        opened_at=r.opened_at,
        contact_name=r.contact_name,
        contact_email=r.contact_email,
        contact_phone=r.contact_phone,
        contact_address=r.contact_address,
        resolution_text=r.resolution_text,
        close_count=finishes,
        category_id=category_id,
        version=1,
        created_at=r.created_at,
        updated_at=r.updated_at,
        **extra,
    )
    try:
        with conflict_savepoint(db):
            db.add(ticket)
            db.flush()
    except IntegrityError as error:
        # A ticket hidden from the look-ups above (one in the recycle bin) is
        # still held by the unique rules.
        rule = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if rule == "uq_tickets_tenant_number":
            raise ImportRefused(
                "number_taken", f"number of ticket {r.id} is in use"
            ) from None
        if rule is not None and rule.endswith("pkey"):
            raise ImportRefused("id_taken", f"id {r.id} is in use") from None
        raise
    _finish_line(db, tenant, r)
    seen_people: set[tuple[UUID, str]] = set()
    for person in r.people:
        if (person.person_id, person.role) in seen_people:
            continue
        seen_people.add((person.person_id, person.role))
        db.add(
            TicketPerson(
                tenant_id=tenant,
                ticket_id=ticket.id,
                person_id=person.person_id,
                role=person.role,
                source=ORIGIN,
                added_at=r.created_at,
            )
        )
    seen_links: set[tuple[str, UUID | str | None]] = set()
    for link in module_links:
        marker = (link.kind, link.ref_id or link.ref_text)
        if marker in seen_links:
            continue
        seen_links.add(marker)
        db.add(
            TicketLinkRow(
                tenant_id=tenant,
                ticket_id=ticket.id,
                kind=link.kind,
                ref_id=link.ref_id,
                ref_text=link.ref_text,
                label=link.label,
            )
        )
    db.flush()
    return ticket.id, ADDED, ()


def _finish_line(db: Session, tenant: UUID, r: ImportTicket) -> None:
    """A resolved, closed or cancelled ticket gets ONE status line for its finish,
    made by the import, so a past month's figures read it from the history and
    stay put when the ticket is later reopened, merged or cancelled. The finish
    is the first of the source's two dates, else the ticket's own updated_at
    (the source gave no date). A later closing is not a second finish, and a
    history the source also sends adds its own lines beside this one."""
    if r.status not in (Status.RESOLVED, Status.CLOSED, Status.CANCELLED):
        return
    dates = [
        (at, name)
        for at, name in ((r.resolved_at, "resolved"), (r.closed_at, "closed"))
        if at is not None
    ]
    if r.status is Status.CANCELLED:
        # dated by when it was closed, else when it last changed; never by the
        # resolved date of an earlier round
        at, name = r.closed_at or r.updated_at, Status.CANCELLED.value
    elif dates:
        at, name = min(dates, key=lambda x: x[0])
    else:
        at, name = r.updated_at, r.status.value
    db.add(
        TenantTicketChange(
            id=uuid5(r.id, "import-finish-line"),
            tenant_id=tenant,
            ticket_id=r.id,
            field="status",
            old_value=Status.OPEN.value,
            new_value=name,
            kind="change",
            effective_at=at,
            recorded_at=at,
            actor_kind=ORIGIN,
            origin=ORIGIN,
        )
    )
    db.flush()


def _comment(db: Session, scope: TenantScope, r: ImportComment) -> Outcome:
    tenant = _scope(scope)
    _scan(r, f"comment {r.id}")
    for name in ("created_at", "edited_at", "deleted_at"):
        _aware(getattr(r, name), name)
    if not (r.body or "").strip():
        raise ImportRefused("bad_body", f"comment {r.id} is empty")
    for name, value, limit in (
        ("author_kind", r.author_kind, 16),
        ("author_email", r.author_email, 320),
        ("author_code", r.author_code, 120),
    ):
        _fits(r.id, name, value, limit)
    existing = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant, TenantTicketComment.id == r.id
        )
    )
    if existing is not None:
        if existing.ticket_id != r.ticket_id:
            raise ImportRefused("id_taken", f"id {r.id} belongs to another ticket")
        return _outcome(
            existing.id,
            _differing(
                [
                    ("body", existing.body, r.body),
                    ("is_internal", existing.is_internal, r.is_internal),
                    ("author_id", existing.author_id, r.author_id),
                    ("author_kind", existing.author_kind, r.author_kind),
                    ("edited_at", existing.edited_at, r.edited_at),
                    ("deleted_at", existing.deleted_at, r.deleted_at),
                    ("created_at", existing.created_at, r.created_at),
                    ("author_email", existing.author_email, r.author_email),
                    ("author_code", existing.author_code, r.author_code),
                    ("edited_by_id", existing.edited_by_id, r.edited_by_id),
                    ("deleted_by_id", existing.deleted_by_id, r.deleted_by_id),
                ]
            ),
        )
    _ticket_exists(db, scope, r.ticket_id)
    db.add(
        TenantTicketComment(
            id=r.id,
            tenant_id=tenant,
            ticket_id=r.ticket_id,
            body=r.body,
            is_internal=r.is_internal,
            author_id=r.author_id,
            author_kind=r.author_kind,
            author_email=r.author_email,
            author_code=r.author_code,
            edited_at=r.edited_at,
            edited_by_id=r.edited_by_id,
            deleted_at=r.deleted_at,
            deleted_by_id=r.deleted_by_id,
            created_at=r.created_at,
            updated_at=r.edited_at or r.created_at,
        )
    )
    db.flush()
    return r.id, ADDED, ()


def _mention(db: Session, scope: TenantScope, r: ImportMention) -> Outcome:
    _scan(r, f"mention on {r.comment_id}")
    tenant = _scope(scope)
    _aware(r.added_at, "added_at")
    _aware(r.removed_at, "removed_at")
    if r.removed_at is not None and r.removed_at < r.added_at:
        raise ImportRefused(
            "bad_time", f"mention on {r.comment_id} was removed before it was added"
        )
    comment = db.scalar(
        select(TenantTicketComment).where(
            TenantTicketComment.tenant_id == tenant,
            TenantTicketComment.id == r.comment_id,
        )
    )
    if comment is None:
        raise ImportRefused(
            "unknown_comment", f"comment {r.comment_id} is not imported"
        )
    if comment.ticket_id != r.ticket_id:
        raise ImportRefused("id_taken", f"comment {r.comment_id} is on another ticket")
    rows = db.scalars(
        select(TicketMention).where(
            TicketMention.tenant_id == tenant,
            TicketMention.comment_id == r.comment_id,
            TicketMention.person_id.is_(None)
            if r.person_id is None
            else TicketMention.person_id == r.person_id,
            TicketMention.team_id.is_(None)
            if r.team_id is None
            else TicketMention.team_id == r.team_id,
        )
    ).all()
    for row in rows:
        if row.added_at == r.added_at:
            return _outcome(
                row.id, _differing([("removed_at", row.removed_at, r.removed_at)])
            )
    if r.removed_at is None and any(row.removed_at is None for row in rows):
        raise ImportRefused(
            "id_taken", f"comment {r.comment_id} already has this mention"
        )
    row = TicketMention(
        tenant_id=tenant,
        comment_id=r.comment_id,
        ticket_id=r.ticket_id,
        person_id=r.person_id,
        team_id=r.team_id,
        added_at=r.added_at,
        removed_at=r.removed_at,
        created_at=r.added_at,
        updated_at=r.removed_at or r.added_at,
    )
    db.add(row)
    db.flush()
    return row.id, ADDED, ()


def _change(db: Session, scope: TenantScope, r: ImportChange) -> Outcome:
    _scan(r, f"change {r.id}")
    tenant = _scope(scope)
    _aware(r.effective_at, "effective_at")
    name = (r.field or "").strip()
    if not name or len(name) > _MAX_FIELD:
        raise ImportRefused("bad_field", f"change {r.id} has no usable field name")
    _fits(r.id, "actor_kind", r.actor_kind, 16)
    if isinstance(r.order, bool) or not isinstance(r.order, int) or r.order < 0:
        raise ImportRefused("no_order", f"change {r.id} has no order number")
    existing = db.scalar(
        select(TenantTicketChange).where(
            TenantTicketChange.tenant_id == tenant, TenantTicketChange.id == r.id
        )
    )
    if existing is not None:
        if existing.ticket_id != r.ticket_id:
            raise ImportRefused("id_taken", f"id {r.id} belongs to another ticket")
        return _outcome(
            existing.id,
            _differing(
                [
                    ("field", existing.field, name),
                    ("old_value", existing.old_value, r.old_value),
                    ("new_value", existing.new_value, r.new_value),
                    ("effective_at", existing.effective_at, r.effective_at),
                    ("reason", existing.reason, r.reason),
                    ("actor_id", existing.actor_id, r.actor_id),
                    ("actor_kind", existing.actor_kind, r.actor_kind),
                    ("order", existing.line_no, r.order),
                ]
            ),
        )
    _ticket_exists(db, scope, r.ticket_id)
    if db.scalar(
        select(TenantTicketChange.id).where(
            TenantTicketChange.tenant_id == tenant,
            TenantTicketChange.ticket_id == r.ticket_id,
            TenantTicketChange.line_no == r.order,
            # Only the source's own lines count: a change made here carries a
            # number of its own and must not take the source's line 1.
            TenantTicketChange.origin == ORIGIN,
        )
    ):
        raise ImportRefused(
            "double_order", f"change {r.id} repeats an order number of its ticket"
        )
    db.add(
        TenantTicketChange(
            id=r.id,
            tenant_id=tenant,
            ticket_id=r.ticket_id,
            field=name,
            old_value=r.old_value,
            new_value=r.new_value,
            reason=r.reason,
            kind="change",
            effective_at=r.effective_at,
            recorded_at=r.effective_at,
            actor_kind=r.actor_kind,
            actor_id=r.actor_id,
            origin=ORIGIN,
            line_no=r.order,
        )
    )
    db.flush()
    return r.id, ADDED, ()


def _confirmation(db: Session, scope: TenantScope, r: ImportConfirmation) -> Outcome:
    tenant = _scope(scope)
    _scan(r, f"round {r.round} of {r.ticket_id}")
    for name in (
        "asked_at",
        "settled_at",
        "due_at",
        "token_expires_at",
        "token_opened_at",
    ):
        _aware(getattr(r, name), name)
    if r.state not in CONFIRMATION_STATES or r.round < 1:
        raise ImportRefused("bad_state", f"round {r.round} of {r.ticket_id}")
    if r.settled_at is not None and r.settled_at < r.asked_at:
        raise ImportRefused(
            "bad_time",
            f"round {r.round} of {r.ticket_id} was settled before it was asked",
        )
    if r.settled_via is not None and r.settled_via not in CONFIRMATION_VIAS:
        raise ImportRefused(
            "bad_state", f"round {r.round} of {r.ticket_id}: unknown way of answering"
        )
    if (r.state == "asked") != (r.settled_at is None):
        raise ImportRefused(
            "bad_state", f"round {r.round} of {r.ticket_id}: settled_at disagrees"
        )
    _fits(r.ticket_id, "settled_via", r.settled_via, 16)
    _fits(r.ticket_id, "settled_by_kind", r.settled_by_kind, 16)
    digest = r.token_digest.strip().lower() if r.token_digest else None
    if digest is not None and (
        len(digest) != 64 or set(digest) - set("0123456789abcdef")
    ):
        raise ImportRefused(
            "bad_field", f"token digest of {r.ticket_id} is not a SHA-256"
        )
    ticket = _ticket_exists(db, scope, r.ticket_id)
    rows = db.scalars(
        select(TicketConfirmation).where(
            TicketConfirmation.tenant_id == tenant,
            TicketConfirmation.ticket_id == r.ticket_id,
        )
    ).all()
    for row in rows:
        if row.round == r.round:
            return _outcome(
                row.id,
                _differing(
                    [
                        ("state", row.state, r.state),
                        ("asked_at", row.asked_at, r.asked_at),
                        ("asked_by_id", row.asked_by_id, r.asked_by_id),
                        ("due_at", row.due_at, r.due_at),
                        ("settled_at", row.settled_at, r.settled_at),
                        ("settled_via", row.settled_via, r.settled_via),
                        ("settled_by_kind", row.settled_by_kind, r.settled_by_kind),
                        ("settled_by_id", row.settled_by_id, r.settled_by_id),
                        ("note", row.note, r.note),
                        ("token_digest", row.token_digest, digest),
                        ("token_expires_at", row.token_expires_at, r.token_expires_at),
                        ("token_opened_at", row.token_opened_at, r.token_opened_at),
                    ]
                ),
            )
    if r.state == "asked" and Status(ticket.status) is not Status.RESOLVED:
        raise ImportRefused(
            "bad_state",
            f"round {r.round} waits on {r.ticket_id}, which is not resolved",
        )
    if r.state == "asked" and any(row.state == "asked" for row in rows):
        raise ImportRefused(
            "second_open_round", f"{r.ticket_id} already has a round waiting"
        )
    if digest is not None and db.scalar(
        select(TicketConfirmation.id).where(
            TicketConfirmation.tenant_id == tenant,
            TicketConfirmation.token_digest == digest,
        )
    ):
        raise ImportRefused("digest_taken", f"a link digest of {r.ticket_id} is in use")
    row = TicketConfirmation(
        tenant_id=tenant,
        ticket_id=r.ticket_id,
        round=r.round,
        state=r.state,
        asked_at=r.asked_at,
        asked_by_id=r.asked_by_id,
        due_at=r.due_at,
        settled_at=r.settled_at,
        settled_by_kind=r.settled_by_kind,
        settled_by_id=r.settled_by_id,
        settled_via=r.settled_via,
        note=r.note,
        token_digest=digest,
        token_expires_at=r.token_expires_at,
        token_opened_at=r.token_opened_at,
        created_at=r.asked_at,
        updated_at=r.settled_at or r.asked_at,
    )
    db.add(row)
    db.flush()
    return row.id, ADDED, ()


def _relation(db: Session, scope: TenantScope, r: ImportRelation) -> Outcome:
    tenant = _scope(scope)
    _scan(r, f"relation of {r.ticket_id}")
    _aware(r.at, "at")
    kind = r.kind.strip()
    if r.ticket_id == r.other_id or not kind:
        raise ImportRefused("bad_relation", f"relation of {r.ticket_id}")
    _fits(r.ticket_id, "kind", kind, 40)
    _fits(r.ticket_id, "actor_kind", r.actor_kind, 16)
    _ticket_exists(db, scope, r.ticket_id)
    _ticket_exists(db, scope, r.other_id)
    present = db.scalars(
        select(TicketRelation).where(
            TicketRelation.tenant_id == tenant,
            TicketRelation.ticket_id == r.ticket_id,
        )
    ).all()
    for row in present:
        if row.other_id == r.other_id and row.kind == kind:
            return _outcome(
                None,
                _differing([("reason", row.reason, r.reason), ("at", row.at, r.at)]),
            )
        if kind == "merged_into" and row.kind == "merged_into":
            raise ImportRefused(
                "bad_relation", f"{r.ticket_id} is already merged into another"
            )
    db.add(
        TicketRelation(
            tenant_id=tenant,
            ticket_id=r.ticket_id,
            other_id=r.other_id,
            kind=kind,
            reason=r.reason,
            actor_kind=r.actor_kind or ORIGIN,
            actor_id=r.actor_id,
            at=r.at,
            created_at=r.at,
            updated_at=r.at,
        )
    )
    db.flush()
    return None, ADDED, ()


# ── the public commands ─────────────────────────────────────────────────────


def import_ticket(db: Session, *, scope: TenantScope, record: ImportTicket) -> UUID:
    return _ticket(db, scope, record)[0]  # type: ignore[return-value]


def import_comment(db: Session, *, scope: TenantScope, record: ImportComment) -> UUID:
    return _comment(db, scope, record)[0]  # type: ignore[return-value]


def import_mention(db: Session, *, scope: TenantScope, record: ImportMention) -> UUID:
    return _mention(db, scope, record)[0]  # type: ignore[return-value]


def import_change(db: Session, *, scope: TenantScope, record: ImportChange) -> UUID:
    return _change(db, scope, record)[0]  # type: ignore[return-value]


def import_confirmation(
    db: Session, *, scope: TenantScope, record: ImportConfirmation
) -> UUID:
    return _confirmation(db, scope, record)[0]  # type: ignore[return-value]


def import_relation(db: Session, *, scope: TenantScope, record: ImportRelation) -> None:
    _relation(db, scope, record)


# ── counting ────────────────────────────────────────────────────────────────

_R = TypeVar("_R")


@dataclass(slots=True)
class ImportBatch:
    """Runs records through the importer and counts them, per record kind:
    ``added``, ``already`` (a rerun that found the same record), ``differs`` (a
    rerun that found the record changed in the source: counted per kind and
    field name, the stored record is NOT overwritten) and ``refused`` by code.
    A refusal leaves the caller's save as it was, so the batch carries on."""

    scope: TenantScope
    added: Counter[str] = field(default_factory=Counter)
    already: Counter[str] = field(default_factory=Counter)
    differs: Counter[tuple[str, str]] = field(default_factory=Counter)
    refused: Counter[tuple[str, str]] = field(default_factory=Counter)
    #: Links the application holds itself (their kind says so): not stored
    #: here, counted per kind so the run shows how many were left to it.
    held_elsewhere: Counter[str] = field(default_factory=Counter)

    def _run(
        self,
        kind: str,
        db: Session,
        step: Callable[[Session, TenantScope, _R], Outcome],
        record: _R,
    ) -> object | None:
        try:
            result, state, fields = step(db, self.scope, record)
        except ImportRefused as refusal:
            self.refused[(kind, refusal.code)] += 1
            return None
        if state == ADDED:
            self.added[kind] += 1
        elif state == DIFFERS:
            for name in fields:
                self.differs[(kind, name)] += 1
        else:
            self.already[kind] += 1
        return result

    def ticket(self, db: Session, record: ImportTicket) -> UUID | None:
        result = self._run("ticket", db, _ticket, record)
        if result is not None and record.links:
            kinds = {k.code: k for k in ticketing_ports().link_kinds}
            for link in record.links:
                if kinds.get(link.kind) and kinds[link.kind].held_by != "module":
                    self.held_elsewhere[link.kind] += 1
        return result  # type: ignore[return-value]

    def comment(self, db: Session, record: ImportComment) -> UUID | None:
        return self._run("comment", db, _comment, record)  # type: ignore[return-value]

    def mention(self, db: Session, record: ImportMention) -> UUID | None:
        return self._run("mention", db, _mention, record)  # type: ignore[return-value]

    def change(self, db: Session, record: ImportChange) -> UUID | None:
        return self._run("change", db, _change, record)  # type: ignore[return-value]

    def confirmation(self, db: Session, record: ImportConfirmation) -> UUID | None:
        return self._run("confirmation", db, _confirmation, record)  # type: ignore[return-value]

    def relation(self, db: Session, record: ImportRelation) -> None:
        self._run("relation", db, _relation, record)


__all__ = [
    "ORIGIN",
    "REFUSALS",
    "ImportBatch",
    "ImportRefused",
    "import_change",
    "import_comment",
    "import_confirmation",
    "import_mention",
    "import_relation",
    "import_ticket",
]
