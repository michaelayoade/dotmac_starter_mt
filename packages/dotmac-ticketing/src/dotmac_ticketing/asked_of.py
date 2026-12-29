"""What other modules ask of a ticket without reading its tables.

Each function asks no right: the caller asks its own, and gives nothing of the
answer to a page without."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TenantTicket, TicketCategory


@dataclass(frozen=True, slots=True)
class HeldTicket:
    number: str
    assigned_to_id: UUID | None
    assigned_team_id: UUID | None
    status: str


def ticket_held(db: Session, tenant_id: UUID, ticket_id: UUID) -> HeldTicket | None:
    """Who has this company's ticket; none for no ticket."""
    ticket = db.get(TenantTicket, ticket_id)
    if ticket is None or ticket.tenant_id != tenant_id:
        return None
    return HeldTicket(
        ticket.number, ticket.assigned_to_id, ticket.assigned_team_id, ticket.status
    )


def ticket_sort(db: Session, tenant_id: UUID, category_id: UUID | None) -> str | None:
    """The name of this company's category."""
    if category_id is None:
        return None
    category = db.get(TicketCategory, category_id)
    if category is None or category.tenant_id != tenant_id:
        return None
    return str(category.name)


def open_counts_of(
    db: Session,
    tenant_id: UUID,
    person_ids: Sequence[UUID],
    finished: Collection[str],
) -> dict[UUID, int]:
    """How many tickets outside the ``finished`` statuses each person holds."""
    rows = db.execute(
        select(TenantTicket.assigned_to_id, func.count())
        .where(
            TenantTicket.tenant_id == tenant_id,
            TenantTicket.assigned_to_id.in_(list(person_ids)),
            TenantTicket.status.notin_(list(finished)),
        )
        .group_by(TenantTicket.assigned_to_id)
    )
    return {row[0]: row[1] for row in rows}
