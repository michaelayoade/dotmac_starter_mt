"""What a rule may do with a lead besides its steps. Neither touches money, a
price or an approval. The rule's maker holds the right, at the save and at every
run.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from uuid import UUID

from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.doctype_resource import ActionRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_party import confirmed_addresses
from sqlalchemy import func, select, text

from dotmac_sales.definitions import _give, _make_customer, _reached_elsewhere
from dotmac_sales.models import Lead
from dotmac_sales.settings import RULE_ACCOUNTS_A_DAY


def _give_lead(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    """Only a lead nobody has: a rule never takes one from somebody."""
    lead = ctx.db.scalar(
        select(Lead)
        .where(Lead.tenant_id == ctx.tenant_id, Lead.id == about.record_id)
        .with_for_update()
    )
    if about.kind != "lead" or lead is None:
        raise ActionRefused("This is not a lead")
    if lead.owner_id is not None:
        return "Already with somebody."
    _give(ctx, lead.id, {"owner": UUID(values["person"])})
    return "Lead given."


_BY_RULE = "sales.lead.made_customer_by_rule"


def _confirmed(ctx: ListContext, party_id: UUID | None) -> bool:
    """An e-mail or telephone number its holder confirmed. One only typed, by a
    stranger too, proves nothing."""
    return party_id is not None and any(
        confirmed_addresses(ctx.db, ctx.tenant_id, party_id, channel)
        for channel in ("email", "phone")
    )


def _opened_lately(ctx: ListContext) -> int:
    """By rules, in the last 24 hours. One at a time, so two runs can't both
    take the last place."""
    if ctx.db.get_bind().dialect.name == "postgresql":
        ctx.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{ctx.tenant_id}:{_BY_RULE}"},
        )
    return int(
        ctx.db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.action == _BY_RULE,
                AuditEvent.created_at > ctx.now - timedelta(days=1),
            )
        )
        or 0
    )


def _accept_customer(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    """Only where nobody else is reached at their e-mail or phone: else a person
    looks."""
    lead = ctx.db.scalar(
        select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.id == about.record_id)
    )
    if about.kind != "lead" or lead is None or not ctx.can("customers.manage"):
        raise ActionRefused("This rule may not open an account for this")
    if not _confirmed(ctx, lead.party_id):
        return "Left for a person: no e-mail or phone they confirmed."
    if _reached_elsewhere(ctx, lead.party_id):
        return "Left for a person: somebody else has this e-mail or phone."
    if _opened_lately(ctx) >= int(
        resolve(ctx.db, RULE_ACCOUNTS_A_DAY, tenant_id=ctx.tenant_id)
    ):
        return "Left for a person: rules have opened today's number of accounts."
    _make_customer(ctx, lead.id, {})
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="service",
        actor_id="sales.accept_customer",
        action=_BY_RULE,
        entity_type="sales.lead",
        entity_id=str(lead.id),
    )
    return "Customer account opened."


offer_effect(
    Effect(
        code="accept_customer",
        label="Make the lead's person a customer",
        right="customers.manage",
        fields=(),
        run=_accept_customer,
    )
)

offer_effect(
    Effect(
        code="give_lead",
        label="Give the lead to somebody",
        right="sales.lead.give",
        fields=(EffectField("person", "To", kind="person"),),
        run=_give_lead,
    )
)

__all__: list[str] = []
