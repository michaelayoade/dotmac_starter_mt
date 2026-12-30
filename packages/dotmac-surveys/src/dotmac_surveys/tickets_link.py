"""Surveys with Ticketing and Customers: who to ask about a closed ticket."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import party_of
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_ticketing.service import get_ticket
from sqlalchemy.orm import Session

from dotmac_surveys.sending import CLOSED_TICKET


def closed_ticket(
    db: Session, tenant_id: UUID, ticket_id: UUID
) -> tuple[str, UUID] | None:
    ticket = get_ticket(
        db, scope=TenantScope(tenant_id), ticket_id=ticket_id, required=False
    )
    if ticket is None or ticket.customer_id is None:
        return None
    person = party_of(db, tenant_id, ticket.customer_id)
    if person is None:
        return None
    return f"{ticket.id}:{ticket.close_count}", person


module = ModuleManifest(
    code="surveys_tickets",
    version="0.1.0",
    joins=("surveys", "ticketing", "customers"),
    effects=("none",),
    contributions=(
        Contribution(CLOSED_TICKET, Partner("surveys_tickets", closed_ticket)),
    ),
)

__all__ = ["closed_ticket", "module"]
