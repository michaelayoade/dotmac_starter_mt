"""The screens' wording and reads: labels, previews, search, subject names.

Everything here needs the newer UI and kernel parts; the core imports none of it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_ui.entities import EntityRef
from dotmac_ui.previews import Fact, PreviewViewer, RecordPreview
from dotmac_ui.values import StateValue, StatusView
from sqlalchemy.orm import Session

from dotmac_ticketing import (
    TICKET_KIND,
    CreateTicket,
    Holds,
    TicketActor,
    TicketFilter,
    ticketing_ports,
)
from dotmac_ticketing import (
    get_ticket as core_get_ticket,
)
from dotmac_ticketing import (
    list_tickets as core_list_tickets,
)
from dotmac_ticketing import (
    open_ticket as core_open_ticket,
)
from dotmac_ticketing import (
    people_names as core_people_names,
)
from dotmac_ticketing.contracts import RequesterScope
from dotmac_ticketing.screens.ports import screen_ports

STATUS_LABELS: dict[str, tuple[str, str]] = {
    "new": ("New", "info"),
    "open": ("Open", "info"),
    "pending": ("Pending", "warning"),
    "waiting_on_customer": ("Waiting on customer", "warning"),
    "on_hold": ("On hold", "neutral"),
    "resolved": ("Resolved", "positive"),
    "closed": ("Closed", "neutral"),
    "cancelled": ("Cancelled", "neutral"),
    "merged": ("Merged", "neutral"),
}
PRIORITY_LABELS: dict[str, tuple[str, str]] = {
    "low": ("Low", "neutral"),
    "medium": ("Medium", "info"),
    "high": ("High", "warning"),
    "urgent": ("Urgent", "negative"),
}


def status_view(value: str) -> StatusView:
    label, tone = STATUS_LABELS.get(value, (value, "neutral"))
    return StatusView(label, tone)


def priority_view(value: str) -> StatusView:
    label, tone = PRIORITY_LABELS.get(value, (value, "neutral"))
    return StatusView(label, tone)


def subject_refs(
    db: Session,
    scope: TenantScope,
    ticket_ids: Sequence[UUID],
    viewer: PreviewViewer,
) -> Mapping[UUID, EntityRef]:
    if not ticket_ids:
        return {}
    return screen_ports().subjects.for_tickets(db, scope, list(ticket_ids), viewer)


def display_date(db: Session, scope: TenantScope, value: datetime | None) -> str:
    """A date in the tenant's time zone and date format, as the record page draws."""
    if value is None:
        return ""
    try:
        with db.begin_nested():
            zone_name, date_format = (
                str(
                    resolve_value(
                        db, SettingDomain.display, key, tenant_id=scope.tenant_id
                    )
                )
                for key in ("timezone", "date_format")
            )
            zone = ZoneInfo(zone_name)
    except Exception:
        zone, date_format = ZoneInfo("UTC"), "%d %b %Y"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(zone).strftime(date_format)


def load_ticket_preview(
    db: Session, scope: TenantScope, record_id: str, viewer: PreviewViewer
) -> RecordPreview | None:
    """Quick View facts for one ticket; None when missing, malformed or hidden."""
    if not viewer.holds("ticketing.read"):
        return None
    try:
        ticket_id = UUID(record_id)
    except ValueError:
        return None
    ticket = core_get_ticket(db, scope=scope, ticket_id=ticket_id, required=False)
    if ticket is None:
        return None
    names = core_people_names(db, scope, [ticket.assigned_to_id])
    subject = subject_refs(db, scope, [ticket.id], viewer).get(ticket.id)
    assignee = names.get(ticket.assigned_to_id) if ticket.assigned_to_id else None
    facts = (
        Fact("Priority", StateValue.present(priority_view(ticket.priority)), "status"),
        Fact(
            "Assigned to",
            StateValue.present(assignee) if assignee else StateValue.not_applicable(),
        ),
        Fact(
            "Customer",
            StateValue.present(subject) if subject else StateValue.not_applicable(),
            "entity",
        ),
        Fact(
            "Created",
            StateValue.present(display_date(db, scope, ticket.created_at)),
        ),
    )
    return RecordPreview(
        ref=EntityRef(TICKET_KIND, str(ticket.id), f"{ticket.number} {ticket.title}"),
        status=status_view(ticket.status),
        facts=facts,
    )


def search_tickets(
    db: Session, scope: TenantScope, text: str, limit: int = 5
) -> list[tuple[EntityRef, str]]:
    """Exact number, then number starts with, then title contains."""
    needle = text.strip()
    if len(needle) < 2:
        return []
    rows = core_list_tickets(
        db,
        scope=scope,
        filters=TicketFilter(text=needle),
        sort="number",
        descending=False,
        limit=max(limit * 4, 20),
    )
    low = needle.casefold()

    def rank(t: Any) -> tuple[int, str]:
        n = t.number.casefold()
        return (0 if n == low else 1 if n.startswith(low) else 2, n)

    return [
        (EntityRef(TICKET_KIND, str(t.id), t.number), status_view(t.status).label)
        for t in sorted(rows, key=rank)[:limit]
    ]


def open_with_subject(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    command: CreateTicket,
    key: str,
    subject_id: UUID | None,
    requester: RequesterScope | None = None,
):
    """Open a ticket and link its customer; all or nothing.

    The core's commands save nothing of their own, so a refused customer would
    leave the new ticket pending in the page's save. The screens are the
    application here: they close that gap with the kernel's own savepoint, so a
    refusal undoes the ticket and the page can show the error.
    """
    with screen_ports().atomic(db):
        return core_open_ticket(
            db,
            scope=scope,
            actor=actor,
            holds=holds,
            command=command,
            key=key,
            on_created=_attach(db, scope, subject_id),
            requester=requester,
        )


def _attach(
    db: Session, scope: TenantScope, subject_id: UUID | None
) -> Callable[[Any], None] | None:
    if subject_id is None:
        return None

    def attach(ticket: Any) -> None:
        screen_ports().subjects.attach(db, scope, ticket.id, subject_id)

    return attach


__all__ = [
    "PRIORITY_LABELS",
    "STATUS_LABELS",
    "display_date",
    "load_ticket_preview",
    "open_with_subject",
    "priority_view",
    "search_tickets",
    "status_view",
    "subject_refs",
]
_ = (Mapping, Sequence, CreateTicket, ticketing_ports)
