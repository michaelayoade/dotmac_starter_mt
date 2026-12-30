"""What an automation rule may open: a ticket, by the module's own command."""

from __future__ import annotations

from collections.abc import Mapping

from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext

from dotmac_ticketing.actions import WORK, open_ticket
from dotmac_ticketing.contracts import CreateTicket, TicketActor


def _open(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    title = f"{values.get('title', '')}: {about.title}".strip(": ")
    open_ticket(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        actor=TicketActor("rule", ref=str(about.rule_id)),
        holds=ctx.can,
        command=CreateTicket(
            title=title[:200],
            description=values.get("description") or None,
            assignment_source="rule",
        ),
        key=key,
    )
    return "Ticket opened."


offer_effect(
    Effect(
        code="ticket",
        label="Open a ticket",
        right=WORK,
        fields=(
            EffectField("title", "Title"),
            EffectField("description", "Description", kind="long", required=False),
        ),
        run=_open,
    )
)
