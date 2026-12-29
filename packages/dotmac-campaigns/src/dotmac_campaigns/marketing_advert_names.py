"""Whose an advert is, told to whoever lists what the networks reported: by the
links kept here (network, account, advert reference), never by a shared id."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select

from dotmac_campaigns.marketing_models import (
    READ,
    CampaignAdvert,
    MarketingCampaign,
)

__all__ = ["LINKS"]

#: ``(network, account, advert reference)``.
Identity = tuple[str, str, str]


class _Links:
    def linked(
        self,
        db: Any,
        tenant_id: UUID,
        identities: Sequence[Identity],
        can: Callable[[str], bool],
    ) -> dict[Identity, str]:
        """The campaign's name; only "Linked" for who may not see campaigns."""
        wanted = set(identities)
        rows = db.execute(
            select(
                CampaignAdvert.source_system,
                CampaignAdvert.account_ref,
                CampaignAdvert.advert_ref,
                MarketingCampaign.name,
            )
            .join(
                MarketingCampaign,
                (MarketingCampaign.tenant_id == CampaignAdvert.tenant_id)
                & (MarketingCampaign.id == CampaignAdvert.marketing_campaign_id),
            )
            .where(
                CampaignAdvert.tenant_id == tenant_id,
                CampaignAdvert.advert_ref.in_(sorted({one[2] for one in wanted})),
            )
        )
        named = can(READ)
        return {
            (row[0], row[1], row[2]): row[3] if named else "Linked"
            for row in rows
            if (row[0], row[1], row[2]) in wanted
        }


LINKS: Final = _Links()
