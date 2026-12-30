"""The link a writer puts in a mailing's text: ``{link}``.

It becomes the address of a public page with the campaign's link code, and
nothing else: never anything that points to a person, a recipient or a
message. Which page: the mailing's own, or the only one that is open.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import published_text
from sqlalchemy import select

from dotmac_campaigns.marketing_links import address, open_landings
from dotmac_campaigns.marketing_models import MarketingCampaign
from dotmac_campaigns.models import Campaign, CampaignRevision, CampaignStep

__all__ = [
    "PLACEHOLDER",
    "link_of",
    "missing",
    "pages",
    "remark",
    "writes_link",
]

PLACEHOLDER: Final = "{link}"

NO_CAMPAIGN: Final = T(
    "campaigns.link.no_campaign",
    "The text has a link, and the mailing is part of no campaign.",
)
NO_PAGE: Final = T(
    "campaigns.link.no_page",
    "The text has a link, and no public page is open for it to lead to.",
)
WHICH_PAGE: Final = T(
    "campaigns.link.which_page",
    "The text has a link, several pages are open and the mailing names none "
    "that is open.",
)
NO_ADDRESS: Final = ADDRESS_NOT_SET
REFUSALS: Final = (NO_CAMPAIGN, NO_PAGE, WHICH_PAGE, NO_ADDRESS)
NOT_WRITTEN: Final = (
    "The text has no {link}: who comes from this mailing is not counted for "
    "its campaign."
)


def pages(db: Any, tenant_id: UUID) -> list[tuple[str, str]]:
    """Every public page open now, for the form's choice."""
    return [(str(row[0]), str(row[1])) for row in open_landings(db, tenant_id)]


def writes_link(db: Any, row: Campaign) -> bool:
    """Whether a text of the mailing as it is published now has the link."""
    revision_id = row.active_revision_id or db.scalar(
        select(CampaignRevision.id)
        .where(
            CampaignRevision.tenant_id == row.tenant_id,
            CampaignRevision.campaign_id == row.id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    )
    steps = db.execute(
        select(CampaignStep.template_slug, CampaignStep.template_channel).where(
            CampaignStep.tenant_id == row.tenant_id,
            CampaignStep.revision_id == revision_id,
        )
    ).all()
    return any(
        slug and PLACEHOLDER in published_text(db, row.tenant_id, slug, channel)
        for slug, channel in steps
    )


def _found(db: Any, row: Campaign) -> tuple[str, str]:
    """(the finished link, why there is none)."""
    campaign = (
        db.get(MarketingCampaign, row.marketing_campaign_id)
        if row.marketing_campaign_id
        else None
    )
    if campaign is None or campaign.tenant_id != row.tenant_id:
        return "", NO_CAMPAIGN
    open_now = open_landings(db, row.tenant_id)
    if not open_now:
        return "", NO_PAGE
    if row.link_page:
        chosen = [one for one in open_now if str(one[0]) == row.link_page]
    else:
        chosen = open_now if len(open_now) == 1 else []
    if not chosen:
        return "", WHICH_PAGE
    base = app_address(db, row.tenant_id)
    if not base:
        return "", NO_ADDRESS
    return address(base, str(chosen[0][2]), campaign.code), ""


def link_of(db: Any, row: Campaign) -> str:
    """The finished link, or "" where there can be none."""
    return _found(db, row)[0]


def missing(db: Any, row: Campaign) -> str:
    """Why a text with the link can't go, else ""."""
    if not writes_link(db, row):
        return ""
    return _found(db, row)[1]


def remark(db: Any, row: Campaign) -> str:
    """What is said on the mailing before it is sent; "" for nothing."""
    if writes_link(db, row):
        link, why = _found(db, row)
        return f"Link in the message: {link}" if link else str(why)
    return NOT_WRITTEN if row.marketing_campaign_id else ""
