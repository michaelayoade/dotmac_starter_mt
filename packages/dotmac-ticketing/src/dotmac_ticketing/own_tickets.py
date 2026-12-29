"""The tickets given to a person, for who narrows its own records by them."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_ticketing.models import TenantTicket


class OwnTickets:
    def of(self, person_id: UUID) -> tuple[str, Any]:
        """The field a record names a ticket by, and a select of the ids of the
        tickets assigned to this person."""
        mine = select(TenantTicket.id).where(TenantTicket.assigned_to_id == person_id)
        return "ticket_id", mine


__all__ = ["OwnTickets"]
