"""For the inbox: was a ticket made from a conversation."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TicketLinkRow


def made_from_conversation(
    db: Session, tenant_id: UUID, record_id: UUID, since: datetime | None
) -> bool:
    """A ticket was linked to this conversation since then."""
    found = select(TicketLinkRow.ticket_id).where(
        TicketLinkRow.tenant_id == tenant_id,
        TicketLinkRow.kind == "conversation",
        TicketLinkRow.ref_id == record_id,
    )
    if since is not None:
        found = found.where(TicketLinkRow.created_at > since)
    return db.scalar(found.limit(1)) is not None
