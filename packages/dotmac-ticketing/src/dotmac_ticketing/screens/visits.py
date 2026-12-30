"""A visit sent back as not good leaves its ticket's work open."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.actions import MoveRefused, move_ticket
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import TenantTicket

_VISIT: TicketActor = TicketActor("system", ref="visit-sent-back")
#: Finished as far as the ticket says; cancelled and merged ones stay.
_OVER = (Status.RESOLVED.value, Status.CLOSED.value)


def _finished_since(ticket: Any, moment: str | None) -> bool:
    """Resolved or closed after ``moment``: a person's step on the visit
    finished again, which a late event does not undo."""
    if moment is None:
        return False
    sent_back = datetime.fromisoformat(moment)
    return any(
        (at if at.tzinfo else at.replace(tzinfo=UTC)) > sent_back
        for at in (ticket.resolved_at, ticket.closed_at)
        if at is not None
    )


def visit_sent_back(event: Any, db: Session) -> None:
    """A ticket doesn't stay resolved or closed over open work."""
    # imported here: the manifest names this handler
    from dotmac_ticketing.manifest import module

    visit_id = UUID(str(event.payload["visit_id"]))
    since = event.payload.get("sent_back_at")
    for ticket in db.scalars(
        select(TenantTicket).where(
            TenantTicket.tenant_id == event.tenant_id,
            TenantTicket.visit_id == visit_id,
            TenantTicket.status.in_(_OVER),
        )
    ).all():
        if _finished_since(ticket, since):
            continue
        try:
            with acting(db, module, TenantTicket, "reopen", cause="visit_sent_back"):
                move_ticket(
                    db,
                    scope=TenantScope(event.tenant_id),
                    actor=_VISIT,
                    holds=lambda _: False,
                    ticket_id=ticket.id,
                    expected_version=ticket.version,
                    target=Status.OPEN,
                )
        except MoveRefused:  # the application's own guard says no
            continue  # the handler is told and decides
