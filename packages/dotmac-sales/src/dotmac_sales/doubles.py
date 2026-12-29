"""Before a quote for a lead is accepted, which opens an account for its person
or company: who already looks like them among the customers."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_customers import accounts_seen
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.records import Entry, EntryLink
from dotmac_party import Reach, find_doubles, ways_seen
from sqlalchemy import select, true

from dotmac_sales.models import Lead, Quote

__all__ = ["lookalikes", "section"]


def never_used(tenant_id: UUID) -> Any:
    """The people and companies whose only accounts were closed because they
    never had anything."""
    open_ = accounts_seen(tenant_id).subquery()
    closed = accounts_seen(tenant_id).subquery()
    used = select(open_.c.party_id).where(
        open_.c.party_id.is_not(None),
        open_.c.closed_unused.is_(False),
    )
    return select(closed.c.party_id).where(
        closed.c.party_id.is_not(None),
        closed.c.closed_unused.is_(True),
        closed.c.party_id.not_in(used),
    )


def lookalikes(ctx: ListContext, quote: Quote, *, unused_too: bool = True) -> list[Any]:
    """Empty where accepting opens no account: the quote names a customer, or
    the lead's person or company holds one."""
    if quote.customer_id is not None or quote.lead_id is None:
        return []
    lead = ctx.db.get(Lead, quote.lead_id)
    if lead is None or lead.tenant_id != ctx.tenant_id or lead.party_id is None:
        return []
    party = ctx.db.get(Party, lead.party_id)
    seen = accounts_seen(ctx.tenant_id).subquery()
    # one closed as never used says nothing, where that is not asked
    counted = true() if unused_too else seen.c.closed_unused.is_(False)
    if party is None or ctx.db.scalar(
        select(seen.c.id).where(seen.c.party_id == party.id, counted).limit(1)
    ):
        return []
    ways = ways_seen(ctx.tenant_id).subquery()
    reach = tuple(
        Reach(row.channel, row.value)
        for row in ctx.db.execute(
            select(ways.c.channel, ways.c.value).where(
                ways.c.party_id == party.id,
                ways.c.channel.in_(("phone", "email")),
            )
        )
    )
    # looked for among everybody; only who may read customers is told who
    found = find_doubles(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        can=lambda _: True,
        kind=party.party_type,
        name=party.display_name,
        reach=reach,
    )
    ids = [party_id for party_id, _ in found if party_id != party.id]
    if not ids:
        return []
    return list(
        ctx.db.execute(
            select(seen.c.id, seen.c.number, seen.c.name)
            .where(seen.c.party_id.in_(ids), counted)
            .order_by(seen.c.number)
        )
    )


def section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    quote = ctx.db.get(Quote, UUID(str(record_id)))
    if (
        quote is None
        or quote.tenant_id != ctx.tenant_id
        or str(getattr(quote.status, "value", quote.status)) not in ("draft", "sent")
        or not ctx.can("customers.read")
    ):
        return []
    return [
        Entry(
            str(account.id),
            ctx.now,
            account.number,
            account.name,
            link=EntryLink(kind="customer", id=str(account.id)),
        )
        for account in lookalikes(ctx, quote)
    ][offset : offset + limit]
