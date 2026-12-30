"""Whose ticket a visit is made from, and at which service. Runs exactly while
visits, ticketing and customers all run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers import party_of
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_ticketing.models import TenantTicket
from sqlalchemy.orm import Session

from dotmac_work_orders.records import TICKET_POINT


def of_ticket(
    db: Session, tenant_id: UUID, ticket_id: UUID
) -> tuple[UUID | None, UUID | None]:
    ticket = db.get(TenantTicket, ticket_id)
    if ticket is None or ticket.tenant_id != tenant_id:
        return None, None
    person = (
        None
        if ticket.customer_id is None
        else party_of(db, tenant_id, ticket.customer_id)
    )
    return person, ticket.service_id


module = ModuleManifest(
    code="work_orders_tickets",
    version="0.1.0",
    joins=("work_orders", "ticketing", "customers"),
    effects=("none",),
    contributions=(
        Contribution(TICKET_POINT, Partner("work_orders_tickets", of_ticket)),
    ),
)

__all__ = ["module", "of_ticket"]
