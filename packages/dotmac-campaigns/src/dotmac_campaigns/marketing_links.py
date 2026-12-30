"""The links of a campaign and of an advert, to copy, with where each leads.

A public page is told by the module that serves it, through
``campaigns.landings``; the link adds the campaign's code, and the advert's
reference, to its address."""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.records import Entry

from dotmac_campaigns.marketing_models import CampaignAdvert, MarketingCampaign

__all__ = [
    "LANDING_POINT",
    "address",
    "advert_links",
    "campaign_links",
    "open_landings",
]

#: ``Partner(code, source)``; ``source(db, tenant_id)`` gives
#: ``(key, name of the page, its path, when it was opened)`` of every public
#: page open now.
LANDING_POINT: Final = "campaigns.landings"


def address(base: str, path: str, code: str, advert_ref: str = "") -> str:
    """``base`` empty: the path alone."""
    query = {"c": code} | ({"a": advert_ref} if advert_ref else {})
    return f"{base.rstrip('/')}{path}?{urlencode(query)}"


def open_landings(db: Any, tenant_id: UUID) -> list[tuple[Any, ...]]:
    try:
        found = active_contributions(LANDING_POINT)
    except ContributionError:
        return []
    return [row for one in found for row in one.target(db, tenant_id)]  # type: ignore[attr-defined]


def _entries(ctx: ListContext, code: str, advert_ref: str = "") -> list[Entry]:
    base = app_address(ctx.db, ctx.tenant_id)
    said = "" if base else f" ({ADDRESS_NOT_SET.default})"
    return [
        Entry(
            id=str(key),
            when=when,
            who="",
            text=f"Leads to {name}: {address(base, path, code, advert_ref)}{said}",
        )
        for key, name, path, when in open_landings(ctx.db, ctx.tenant_id)
    ]


def campaign_links(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(MarketingCampaign, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return _entries(ctx, row.code)[offset : offset + limit]


def advert_links(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    row = ctx.db.get(CampaignAdvert, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    campaign = ctx.db.get(MarketingCampaign, row.marketing_campaign_id)
    if campaign is None:
        return []
    return _entries(ctx, campaign.code, row.advert_ref)[offset : offset + limit]
