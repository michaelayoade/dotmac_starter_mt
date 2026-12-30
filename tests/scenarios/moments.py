"""The moments a measure is worked out from (starter-measures.md), as kept."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import settings
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.models import TenantTicketChange
from sqlalchemy import select


def history(ctx, ticket_id: str, field: str = "status"):  # type: ignore[no-untyped-def]
    """The changes of one field of a ticket, oldest first: who, when, what."""
    c = TenantTicketChange
    return list(
        ctx.db.scalars(
            select(c)
            .where(
                c.tenant_id == ctx.tenant_id,
                c.ticket_id == UUID(ticket_id),
                c.field == field,
            )
            .order_by(c.effective_at, c.ticket_version, c.line_no)
        )
    )


def switch_on(ctx, **values: object) -> None:  # type: ignore[no-untyped-def]
    """Ticket settings, saved by the module's own command."""
    scope = TenantScope(ctx.tenant_id)
    current = settings.ensure_defaults(ctx.db, scope=scope)
    settings.save_settings(
        ctx.db,
        scope=scope,
        actor=TicketActor(kind="staff", party_id=UUID(ctx.actor_id)),
        holds=ctx.can,
        settings=replace(settings.read_settings(ctx.db, scope=scope), **values),
        expected_version=current.version,
    )
