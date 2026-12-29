"""What the Ticket page shows beside its facts, and how a ticket is found.

The conversation is the ticket's comments, the history its recorded changes, the
files and linked tickets lead where their own rights allow. Nothing here draws
or decides.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from dotmac_files import list_file_links
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry, EntryLink, RecordRef
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_ticketing import (
    COMMENT_KIND,
    TICKET_KIND,
    TicketFilter,
)
from dotmac_ticketing import (
    comments_for as core_comments_for,
)
from dotmac_ticketing import (
    get_ticket as core_get_ticket,
)
from dotmac_ticketing import (
    list_ticket_changes as core_list_ticket_changes,
)
from dotmac_ticketing import (
    list_tickets as core_list_tickets,
)
from dotmac_ticketing import (
    names_by_kind as core_names_by_kind,
)
from dotmac_ticketing.contracts import DuplicateMatch, DuplicateProbe
from dotmac_ticketing.duplicates import find_duplicates
from dotmac_ticketing.relations import related_to
from dotmac_ticketing.screens import views
from dotmac_ticketing.screens.definitions import RUNNING
from dotmac_ticketing.service import tickets_by_id

__all__ = [
    "conversation_entries",
    "file_entries",
    "find_tickets",
    "history_entries",
    "linked_entries",
    "who_text",
]

READ = "ticketing.read"
WORK = "ticketing.work"


def _ticket_id(raw: str) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def conversation_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The replies and internal notes, newest first. Empty for a viewer who may not
    read tickets and for an id that is not this tenant's ticket."""
    ticket_id = _ticket_id(record_id)
    if ticket_id is None or not ctx.can(READ):
        return ()
    scope = TenantScope(ctx.tenant_id)
    if core_get_ticket(ctx.db, scope=scope, ticket_id=ticket_id) is None:
        return ()
    comments = core_comments_for(ctx.db, scope, ticket_id, include_internal=True)
    comments = list(reversed(comments))[offset : offset + limit]
    names = core_names_by_kind(
        ctx.db, scope, [(c.author_id, c.author_kind) for c in comments]
    )
    return tuple(
        Entry(
            id=str(c.id),
            when=c.created_at,
            who=who_text(
                names.get(c.author_id) if c.author_id else None,
                c.author_kind,
                c.author_email,
            ),
            text=c.body,
            badge="Internal note" if c.is_internal else "Reply",
            tone="warning" if c.is_internal else "info",
        )
        for c in comments
    )


_FIELD_WORDS = {
    "title": T("tickets.col.title", "Title"),
    "description": T("tickets.col.description", "Description"),
    "status": T("tickets.col.status", "Status"),
    "priority": T("tickets.col.priority", "Priority"),
    "channel": T("tickets.col.channel", "Channel"),
    "assigned_to_id": T("tickets.col.assignee", "Assigned to"),
    "due_at": T("tickets.history.due", "Due"),
    "response_due_at": T("tickets.history.response_due", "First answer due"),
    "tags": T("tickets.col.tags", "Tags"),
}
_ORIGIN_WORDS = {
    "create": T("tickets.history.opened", "Opened"),
    "update": T("tickets.history.edited", "Edited"),
    "transition": T("tickets.history.status", "Status"),
    "assign": T("tickets.history.assigned", "Assigned"),
    "take": T("tickets.history.taken", "Taken"),
    "retimed": T("tickets.history.retimed", "Deadline moved"),
}
_NOBODY = T("tickets.history.nobody", "Nobody")
#: Fields whose text is never repeated here, only that it changed.
_QUIET = frozenset({"description"})
_GROUP_SECONDS = 2


_KIND_WORDS = {
    "staff": "Staff",
    "customer": "Customer",
    "employee": "Employee",
    "system": "System",
    "rule": "Rule",
    "import": "Import",
    "email": "E-mail only",
}


def who_text(name: str | None, kind: str | None, email: str | None) -> str:
    """Who did it, in words: the name (or the address when there is no name), then
    the kind in brackets. A kind nobody recorded stays unknown, never staff."""
    label = _KIND_WORDS.get(str(kind)) if kind else None
    who = name or email
    if who and label:
        return f"{who} ({label})"
    return who or label or "Unknown"


def _words(code: str) -> str:
    return code.replace("_", " ").strip().capitalize()


def _is_id(text: str) -> bool:
    try:
        UUID(text)
    except ValueError:
        return False
    return True


def _value(field: str, raw: str | None, names: dict[str, str]) -> str:
    """One stored value in the list's own words; never an id."""
    if raw in (None, ""):
        return _NOBODY.default if field == "assigned_to_id" else "\u2014"
    text = str(raw)
    if field == "status":
        return views.status_view(text).label
    if field == "priority":
        return views.priority_view(text).label
    if field == "channel":
        return text.replace("_", " ").capitalize()
    if field == "assigned_to_id":
        return names.get(text) or _NOBODY.default
    if field == "tags":
        try:
            import json

            return ", ".join(json.loads(text)) or "\u2014"
        except ValueError:
            return text
    return "\u2014" if _is_id(text) else text


def _groups(changes: Sequence[Any]) -> list[list[Any]]:
    """The lines of one command together: same origin and person, written within
    moments of each other."""
    groups: list[list[Any]] = []
    for c in changes:
        last = groups[-1][-1] if groups else None
        if (
            last is not None
            and last.origin == c.origin
            and last.actor_id == c.actor_id
            and abs((c.recorded_at - last.recorded_at).total_seconds())
            <= _GROUP_SECONDS
        ):
            groups[-1].append(c)
        else:
            groups.append([c])
    return groups


def _group_text(group: Sequence[Any], names: dict[str, str]) -> str:
    by_field = {c.field: c for c in group}
    if group[0].origin == "create":
        parts: list[str] = []
        for field in ("status", "priority", "channel", "assigned_to_id", "tags"):
            line = by_field.get(field)
            if line is None or line.new_value in (None, "", "[]"):
                continue
            value = _value(field, line.new_value, names)
            if field == "assigned_to_id":
                value = f"{_FIELD_WORDS[field].default} {value}"
            elif field in ("priority", "channel"):
                value = f"{value} {_FIELD_WORDS[field].default.lower()}"
            parts.append(value)
        return ", ".join(parts)
    reason = by_field.get("status_reason")
    parts = []
    for c in group:
        if c.field == "status_reason":
            continue
        label = _FIELD_WORDS.get(c.field)
        name = label.default if label else _words(c.field)
        if c.field in _QUIET:
            parts.append(f"{name} changed")
            continue
        text = (
            f"{name}: {_value(c.field, c.old_value, names)} "
            f"\u2192 {_value(c.field, c.new_value, names)}"
        )
        if c.field == "status" and reason is not None and reason.new_value:
            text += f" ({_words(str(reason.new_value))})"
        parts.append(text)
    if reason is not None and "status" not in by_field:
        # a new reason on the status the ticket is already in: say so in words
        was = _words(str(reason.old_value)) if reason.old_value else "none"
        now = _words(str(reason.new_value)) if reason.new_value else "none"
        parts.append(f"Reason: {was} \u2192 {now}")
    return "; ".join(parts)


def history_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """What was done to the ticket, newest first, one line per command (the first
    values are one "Opened" line), in the list's own words with people by name.
    Never an id."""
    ticket_id = _ticket_id(record_id)
    if ticket_id is None or not ctx.can(READ):
        return ()
    scope = TenantScope(ctx.tenant_id)
    if core_get_ticket(ctx.db, scope=scope, ticket_id=ticket_id) is None:
        return ()
    all_changes = core_list_ticket_changes(ctx.db, scope=scope, ticket_id=ticket_id)
    groups = list(reversed(_groups(all_changes)))[offset : offset + limit]
    wanted: list[tuple[UUID, str]] = []
    for group in groups:
        for c in group:
            if c.actor_id:
                wanted.append((c.actor_id, c.actor_kind))
            if c.field == "assigned_to_id":
                for raw in (c.old_value, c.new_value):
                    if raw and _is_id(str(raw)):
                        wanted.append((UUID(str(raw)), "staff"))
    people = core_names_by_kind(ctx.db, scope, wanted)
    names = {str(k): v for k, v in people.items()}
    out: list[Entry] = []
    for group in groups:
        first = group[0]
        word = _ORIGIN_WORDS.get(first.origin)
        out.append(
            Entry(
                id=str(first.id),
                when=first.recorded_at,
                who=who_text(
                    people.get(first.actor_id) if first.actor_id else None,
                    first.actor_kind,
                    first.actor_email,
                ),
                text=_group_text(group, names),
                badge=word.default if word else _words(first.origin),
                tone="positive" if first.origin == "create" else "neutral",
            )
        )
    return tuple(out)


def _seen_ticket(ctx: ListContext, record_id: str) -> UUID | None:
    """The id, for a viewer who may read tickets and a ticket of this tenant."""
    ticket_id = _ticket_id(record_id)
    if ticket_id is None or not ctx.can(READ):
        return None
    scope = TenantScope(ctx.tenant_id)
    if core_get_ticket(ctx.db, scope=scope, ticket_id=ticket_id) is None:
        return None
    return ticket_id


def file_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The files of the ticket and of its conversation, newest first, by name."""
    ticket_id = _seen_ticket(ctx, record_id)
    if ticket_id is None:
        return ()
    scope = TenantScope(ctx.tenant_id)
    owners = [
        (f"ticketing.{TICKET_KIND}", ticket_id, "Ticket", READ),
    ]
    owners += [
        (f"ticketing.{COMMENT_KIND}", c.id, "Internal note", WORK)
        if c.is_internal
        else (f"ticketing.{COMMENT_KIND}", c.id, "Reply", READ)
        for c in core_comments_for(ctx.db, scope, ticket_id, include_internal=True)
    ]
    found = [
        (f, where, right)
        for record_type, owner_id, where, right in owners
        for f in list_file_links(
            ctx.db, scope=scope, record_type=record_type, record_id=owner_id
        )
    ]
    found.sort(key=lambda pair: (pair[0].linked_at, str(pair[0].link_id)), reverse=True)
    return tuple(
        Entry(
            id=str(f.link_id),
            when=f.linked_at,
            who="",
            text=f.original_filename,
            badge=where,
            link=EntryLink(
                route="files:staff:download",
                params={
                    "record_type": f.record_type,
                    "record_id": str(f.record_id),
                    "file_id": str(f.file_id),
                },
                read=right,
            ),
        )
        for f, where, right in found[offset : offset + limit]
    )


_RELATION_WORDS = {
    "related": "Related",
    "duplicate": "Duplicate",
    "merged_into": "Merged",
}


def chosen_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """What the assignment rules chose for this ticket, and why."""
    ticket_id = _seen_ticket(ctx, record_id)
    if ticket_id is None:
        return ()
    # the link of tickets and Workforce; the section is there only with Workforce
    from dotmac_ticketing.chosen_link import chosen_decisions

    return chosen_decisions(ctx, str(ticket_id), limit=limit, offset=offset)


def linked_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The tickets related to, duplicating or merged with this one."""
    ticket_id = _seen_ticket(ctx, record_id)
    if ticket_id is None:
        return ()
    scope = TenantScope(ctx.tenant_id)
    pairs = related_to(ctx.db, scope=scope, ticket_id=ticket_id)
    others = tickets_by_id(ctx.db, scope=scope, ids=[other for _, other in pairs])
    shown = [
        (kind, t)
        for kind, other in reversed(pairs)
        if (t := others.get(other)) is not None and t.deleted_at is None
    ]
    return tuple(
        Entry(
            id=f"{kind}:{t.id}",
            when=t.updated_at,
            who="",
            text=f"{t.number} {t.title}",
            badge=_RELATION_WORDS.get(kind, _words(kind)),
            link=EntryLink(kind=TICKET_KIND, id=str(t.id)),
        )
        for kind, t in shown[offset : offset + limit]
    )


def alike(
    ctx: ListContext, probe: DuplicateProbe, customer_id: UUID | None
) -> list[tuple[DuplicateMatch, Any]]:
    """Open tickets like ``probe`` of the same customer, or of none: another
    customer's ticket with the same words is not the same matter."""
    scope = TenantScope(ctx.tenant_id)
    found = find_duplicates(ctx.db, scope=scope, probe=probe)
    held = tickets_by_id(ctx.db, scope=scope, ids=[m.ticket_id for m in found])
    return [
        (match, ticket)
        for match in found
        if (ticket := held.get(match.ticket_id)) is not None
        and ticket.deleted_at is None
        and (customer_id is None or ticket.customer_id in (None, customer_id))
    ]


def alike_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """On a running ticket: the open ones that may be the same matter."""
    ticket_id = _seen_ticket(ctx, record_id)
    if ticket_id is None:
        return ()
    scope = TenantScope(ctx.tenant_id)
    ticket = core_get_ticket(ctx.db, scope=scope, ticket_id=ticket_id)
    if ticket is None or ticket.status not in RUNNING:
        return ()
    probe = DuplicateProbe(
        title=ticket.title,
        description=ticket.description,
        tags=tuple(str(tag) for tag in ticket.tags or ()),
        exclude_ticket_id=ticket_id,
    )
    return tuple(
        Entry(
            id=str(found.id),
            when=found.updated_at,
            who="",
            text=f"{found.number} {found.title}",
            badge="likely" if match.likely else "possible",
            link=EntryLink(kind=TICKET_KIND, id=str(found.id)),
        )
        for match, found in alike(ctx, probe, ticket.customer_id)[
            offset : offset + limit
        ]
    )


def find_tickets(ctx: ListContext, text: str, limit: int) -> Sequence[RecordRef]:
    """Tickets matching ``text`` (number or title), as references."""
    if not ctx.can(READ):
        return ()
    scope = TenantScope(ctx.tenant_id)
    found = core_list_tickets(
        ctx.db,
        scope=scope,
        filters=TicketFilter(text=text),
        sort="created_at",
        descending=True,
        limit=limit,
        offset=0,
    )
    return tuple(
        RecordRef(TICKET_KIND, str(t.id), f"{t.number} {t.title}") for t in found
    )
