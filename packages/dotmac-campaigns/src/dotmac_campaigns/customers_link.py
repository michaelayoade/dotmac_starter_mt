"""Customers beside campaigns: a chosen customer is put on a campaign's list.

It gives customers' point ``customers.campaigns``, the audience source and what
a campaign "on a date of each person" can ask of customers. It only puts people
on a list: sending stays the campaign's own confirmed step.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_customers import accounts_seen
from dotmac_customers.contracts import AccountStatus
from dotmac_customers.points import CAMPAIGNS_POINT, CampaignRoad
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.records import Entry, EntryLink
from dotmac_party import dates
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns.audience import AUDIENCE_POINT, AudienceSource, give
from dotmac_campaigns.models import Campaign, CampaignRecipient

_SOURCE: Final = "customer"


def people(ctx: ListContext, record_ids: Sequence[UUID]) -> list[UUID]:
    if not ctx.can("customers.read"):
        return []
    seen = accounts_seen(ctx.tenant_id).subquery()
    return [
        party
        for party in ctx.db.scalars(
            select(seen.c.party_id).where(seen.c.id.in_(record_ids))
        )
        if party is not None
    ]


def visible(ctx: ListContext, party_ids: Sequence[UUID]) -> list[UUID]:
    if not ctx.can("customers.read"):
        return []
    seen = accounts_seen(ctx.tenant_id).subquery()
    return list(
        ctx.db.scalars(select(seen.c.party_id).where(seen.c.party_id.in_(party_ids)))
    )


def _add(ctx: ListContext, campaign_id: UUID, party_id: UUID, account_id: UUID) -> None:
    """Once per campaign and person."""
    already = ctx.db.scalar(
        select(CampaignRecipient.id)
        .where(
            CampaignRecipient.tenant_id == ctx.tenant_id,
            CampaignRecipient.campaign_id == campaign_id,
            CampaignRecipient.source_subject_id == str(party_id),
        )
        .limit(1)
    )
    if already is None:
        give(ctx, campaign_id, _SOURCE, [account_id])


def _of(ctx: ListContext, party_id: UUID, limit: int, offset: int) -> list[Entry]:
    """Newest first; who may read is asked by customers, which draws them."""
    rows = ctx.db.execute(
        select(Campaign.id, Campaign.name, Campaign.status, Campaign.created_at)
        .where(
            Campaign.tenant_id == ctx.tenant_id,
            Campaign.id.in_(
                select(CampaignRecipient.campaign_id).where(
                    CampaignRecipient.tenant_id == ctx.tenant_id,
                    CampaignRecipient.source_subject_id == str(party_id),
                )
            ),
        )
        .order_by(Campaign.created_at.desc(), Campaign.id)
        .limit(limit)
        .offset(offset)
    )
    return [
        Entry(
            id=str(found),
            when=made,
            who="",
            text=name,
            badge=str(getattr(status, "value", status)),
            link=EntryLink(kind="campaign", id=str(found)),
        )
        for found, name, status, made in rows
    ]


module: Final = ModuleManifest(
    code="campaigns_customers",
    version="0.1.0",
    joins=("campaigns", "customers"),
    effects=("none",),
    contributions=(
        Contribution(CAMPAIGNS_POINT, CampaignRoad("campaigns", _add, _of)),
        Contribution(AUDIENCE_POINT, AudienceSource(_SOURCE, people, visible)),
    ),
)


# What a campaign "on a date of each person" can ask of customers.


def _accounts(seen: Any) -> Any:
    return select(seen.c.party_id, seen.c.customer_since).where(
        seen.c.party_id.is_not(None)
    )


def _since(db: Session, tenant_id: UUID, day: date, leap: str) -> dict[UUID, date]:
    found: dict[UUID, date] = {}
    seen = accounts_seen(tenant_id).subquery()
    rows = db.execute(
        _accounts(seen).where(
            seen.c.status.notin_((AccountStatus.CLOSED, AccountStatus.DISABLED)),
            dates.falls_on(seen.c.customer_since, day, leap),
        )
    )
    for party, since in rows:
        # with two accounts, from the first
        found[party] = min(since, found.get(party, since))
    return found


def _ended(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    """Customers with no account that is still on; a disabled one gets no
    messages."""
    seen = accounts_seen(tenant_id).subquery()
    rows = db.execute(
        select(seen.c.party_id, seen.c.status).where(seen.c.party_id.in_(ids))
    ).all()
    over = (AccountStatus.CLOSED, AccountStatus.DISABLED)
    still = {party for party, status in rows if status not in over}
    return {party for party, _ in rows} - still


def _statuses(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [(one.value, one.value.capitalize()) for one in AccountStatus]


def _of_status(
    db: Session, tenant_id: UUID, ids: Sequence[UUID], value: str
) -> set[UUID]:
    seen = accounts_seen(tenant_id).subquery()
    rows = db.execute(
        _accounts(seen).where(seen.c.party_id.in_(ids), seen.c.status == value)
    )
    return {party for party, _ in rows}


def _kinds(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [("person", "People"), ("organization", "Companies")]


def _of_kind(
    db: Session, tenant_id: UUID, ids: Sequence[UUID], value: str
) -> set[UUID]:
    return set(
        db.scalars(
            select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id.in_(ids),
                Party.party_type == value,
            )
        )
    )


dates.offer(
    dates.PersonDate("customer_since", "Customer since", _since),
    dates.Leave("ended", _ended),
    dates.Narrow("status", _statuses, _of_status),
    dates.Narrow("kind", _kinds, _of_kind),
)
