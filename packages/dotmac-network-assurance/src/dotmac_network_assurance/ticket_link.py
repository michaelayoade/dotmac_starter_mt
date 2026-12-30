"""A ticket made from an outage, by ticketing's own command: one however many
customers the outage touches. It, and a ticket a hit customer opens while the
outage is on, carry the outage; when it is over their handlers are told and
nothing is closed. Tickets the hit customers opened before it are offered to be
linked, and a person says which. Runs while both modules do."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, EventHandlerSpec, Partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_ticketing import links, service
from dotmac_ticketing.actions import WORK, open_ticket
from dotmac_ticketing.contracts import CreateTicket, LinkRef, TicketActor
from dotmac_ticketing.lifecycle import LifecycleClass, Status
from dotmac_ticketing.models import TenantTicket, TicketLinkRow
from dotmac_ticketing.ports import ticketing_ports
from dotmac_ticketing.screens.points import OUTAGE_LINK
from dotmac_ticketing.screens.told import outage_over
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_assurance.hit import CUSTOMER
from dotmac_network_assurance.models import Impact, Incident
from dotmac_network_assurance.settings import DOMAIN, EARLIER_TICKET_HOURS

_UNFINISHED = tuple(
    status.value
    for status in Status
    if status.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING)
)


def _links() -> bool:
    return any(kind.code == OUTAGE_LINK for kind in ticketing_ports().link_kinds)


def ticket_opened(event: Any, db: Session) -> None:
    """A customer an open outage hits opened a ticket: it carries the outage."""
    if not _links():
        return
    tenant_id = event.tenant_id
    scope = TenantScope(tenant_id)
    ticket = service.get_ticket(
        db,
        scope=scope,
        ticket_id=UUID(str(event.payload["ticket_id"])),
        required=False,
    )
    if ticket is None or ticket.customer_id is None:
        return
    incident = db.scalar(
        select(Impact.incident_id)
        .join(Incident, Incident.id == Impact.incident_id)
        .where(
            Impact.tenant_id == tenant_id,
            Impact.subject_kind == CUSTOMER,
            Impact.subject_ref == str(ticket.customer_id),
            Incident.tenant_id == tenant_id,
            Incident.resolved_at.is_(None),
        )
        .limit(1)
    )
    if incident is None:
        return
    links.add_link(
        db,
        scope=scope,
        actor=TicketActor("system", ref="outage"),
        holds=lambda _right: False,
        ticket_id=ticket.id,
        expected_version=ticket.version,
        link=LinkRef(OUTAGE_LINK, ref_id=incident),
    )


def earlier_tickets(
    db: Session, tenant_id: UUID, incident_id: UUID
) -> list[TenantTicket]:
    """Unfinished tickets of customers this outage hits, opened from the hours
    set before it began, that carry no outage. An ended outage offers none."""
    if not _links():
        return []
    incident = db.get(Incident, incident_id)
    if (
        incident is None
        or incident.tenant_id != tenant_id
        or incident.resolved_at is not None
    ):
        return []
    hit = []
    for ref in db.scalars(
        select(Impact.subject_ref).where(
            Impact.tenant_id == tenant_id,
            Impact.incident_id == incident_id,
            Impact.subject_kind == CUSTOMER,
        )
    ):
        hit.append(UUID(ref))
    if not hit:
        return []
    hours = int(
        resolve_value(db, DOMAIN, EARLIER_TICKET_HOURS.key, tenant_id=tenant_id)
        or EARLIER_TICKET_HOURS.default
    )
    opened = func.coalesce(TenantTicket.opened_at, TenantTicket.created_at)
    carried = select(TicketLinkRow.ticket_id).where(
        TicketLinkRow.tenant_id == tenant_id, TicketLinkRow.kind == OUTAGE_LINK
    )
    return list(
        db.scalars(
            select(TenantTicket)
            .where(
                TenantTicket.tenant_id == tenant_id,
                TenantTicket.customer_id.in_(hit),
                TenantTicket.status.in_(_UNFINISHED),
                TenantTicket.id.notin_(carried),
                opened >= incident.detected_at - timedelta(hours=hours),
            )
            .order_by(opened, TenantTicket.number)
        )
    )


class _Tickets:
    def earlier(
        self, db: Session, tenant_id: UUID, incident_id: UUID
    ) -> list[tuple[str, str]]:
        return [
            (ticket.number, ticket.title)
            for ticket in earlier_tickets(db, tenant_id, incident_id)
        ]

    def link_earlier(
        self, ctx: ListContext, incident_id: UUID, numbers: Sequence[str]
    ) -> bool:
        """Link the ones named, all or none: False where one isn't offered."""
        offered = {
            ticket.number.lower(): ticket
            for ticket in earlier_tickets(ctx.db, ctx.tenant_id, incident_id)
        }
        chosen = dict.fromkeys(number.lower() for number in numbers)
        if not chosen or any(number not in offered for number in chosen):
            return False
        for number in chosen:
            ticket = offered[number]
            links.add_link(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor=TicketActor.staff(ctx.actor.id),
                holds=ctx.can,
                ticket_id=ticket.id,
                expected_version=ticket.version,
                link=LinkRef(OUTAGE_LINK, ref_id=incident_id),
            )
        return True

    def choices(self, ctx: ListContext) -> list[tuple[str, str]]:
        return [("ticket", "Ticket")] if ctx.can(WORK) else []

    def open(self, ctx: ListContext, kind: str, incident_id: UUID, title: str) -> None:
        open_ticket(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            command=CreateTicket(
                title=title[:200],
                links=(LinkRef(OUTAGE_LINK, ref_id=incident_id),) if _links() else (),
            ),
            key=f"outage:{incident_id}",
        )

    def over(self, db: Session, tenant_id: UUID, incident_id: UUID) -> None:
        outage_over(db, tenant_id, incident_id)


module = ModuleManifest(
    code="network_assurance_tickets",
    version="0.1.0a1",
    core=False,
    joins=("network_assurance", "ticketing"),
    # the handler is the assurance module's own code
    job_package="dotmac_network_assurance",
    effects=("none",),
    # on the outage's page: the tickets that carry it
    relations=(
        RelationSpec(
            key="outage_tickets",
            label=LocalizedText("network_assurance.relation.tickets", "Tickets"),
            of="incident",
            list_code="ticketing.ticket",
            filter="outage",
            columns=("number", "title", "status"),
        ),
    ),
    contributions=(
        Contribution(
            "network_assurance.follow_up",
            Partner("network_assurance_tickets", _Tickets()),
        ),
    ),
    event_handlers=(
        EventHandlerSpec(
            event_type="ticketing.ticket.created",
            name="network_assurance_tickets.ticket_of_outage",
            handler="dotmac_network_assurance.ticket_link:ticket_opened",
            after_absence="nothing",
        ),
    ),
)

__all__ = ["module"]
