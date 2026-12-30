"""Whoever is still waiting on a ticket is left out of a campaign on a date of
each person. Runs exactly when ticketing and party run."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.modules import ModuleManifest
from dotmac_party import dates
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.lifecycle import Status, is_open
from dotmac_ticketing.models import TenantTicket as Ticket


def _open_ticket(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    """Somebody who asked and is still waiting."""
    open_ = [status.value for status in Status if is_open(status)]
    return set(
        db.scalars(
            select(Ticket.requested_by_id).where(
                Ticket.tenant_id == tenant_id,
                Ticket.requested_by_id.in_(ids),
                Ticket.status.in_(open_),
            )
        )
    )


dates.offer(
    dates.Leave("complaint", _open_ticket),
)

module = ModuleManifest(
    code="ticketing_dates",
    version="0.1.0",
    joins=("ticketing", "party"),
    effects=("none",),
)

__all__ = ["module"]
