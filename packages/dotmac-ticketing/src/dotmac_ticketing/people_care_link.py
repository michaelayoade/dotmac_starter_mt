"""People with tickets: a leaver's running tickets stand on "To hand over".
Nothing is reassigned by itself. Runs exactly when both run."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_people import AWAY_WORK, HANDOVER, AwayWork, HandoverSource
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, service
from dotmac_ticketing.actions import TicketActor
from dotmac_ticketing.lifecycle import RUNNING
from dotmac_ticketing.models import TenantTicket

_GONE = LocalizedText("people.handover.gone", "This is not theirs any more")
_NOT = LocalizedText("people.handover.not_given", "It can't be given to them")


def _items(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    rows = db.scalars(
        select(TenantTicket)
        .where(
            TenantTicket.tenant_id == tenant_id,
            TenantTicket.assigned_to_id == person,
            TenantTicket.status.in_(RUNNING),
        )
        .order_by(TenantTicket.number)
    )
    return [(str(row.id), f"{row.number}: {row.title}") for row in rows]


def _held(db: Session, tenant_id: UUID, person: UUID, first: date, last: date) -> int:
    """Running tickets they hold: a ticket has no day, so all of them wait."""
    return len(_items(db, tenant_id, person))


def _give(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    scope = TenantScope(ctx.tenant_id)
    ticket = service.get_ticket(ctx.db, scope=scope, ticket_id=UUID(key), lock=True)
    if ticket is None or ticket.assigned_to_id != holder:
        raise ActionRefused(_GONE)
    try:
        actions.assign(
            ctx.db,
            scope=scope,
            actor=TicketActor.staff(UUID(str(ctx.actor_id))),
            holds=ctx.can,
            ticket_id=ticket.id,
            expected_version=ticket.version,
            assignee_id=to,
        )
    except DomainError as refused:
        raise ActionRefused(_NOT) from refused


module = ModuleManifest(
    code="people_ticketing",
    version="0.1.0a1",
    core=False,
    joins=("people", "ticketing"),
    job_package="dotmac_ticketing",
    effects=("none",),
    contributions=(
        Contribution(
            AWAY_WORK,
            AwayWork("ticket", "Tickets held", "ticketing.administer", _held),
        ),
        Contribution(
            HANDOVER,
            HandoverSource("ticket", "Ticket", "ticketing.administer", _items, _give),
        ),
    ),
)

__all__ = ["module"]
