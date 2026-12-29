"""Campaigns that still go by one connection."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import func, select

from dotmac_campaigns.contracts import CampaignStatus
from dotmac_campaigns.models import Campaign

_UNFINISHED: Final = (
    CampaignStatus.SCHEDULED,
    CampaignStatus.SENDING,
    CampaignStatus.PAUSED,
    CampaignStatus.FAILED,
)


class _Holder:
    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        found = db.scalar(
            select(func.count())
            .select_from(Campaign)
            .where(
                Campaign.tenant_id == tenant_id,
                Campaign.connection_id == connection_id,
                Campaign.status.in_(_UNFINISHED),
            )
        )
        return [("campaigns not finished", int(found or 0), "")]


HOLDS_CONNECTIONS: Final = Partner("campaigns", _Holder())
