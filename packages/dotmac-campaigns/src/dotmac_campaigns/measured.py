"""Campaigns' measures of marketing: answers to mailings, per campaign.

One line per answer, dated when it came. Nobody's figure: it is not a measure of
staff, and it is never combined into a score."""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import QueryJoin, asc, field, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.measures import Measure

from dotmac_campaigns.contracts import ObservationKind, taken_in
from dotmac_campaigns.marketing_models import READ, MarketingCampaign
from dotmac_campaigns.models import Campaign, CampaignResponse

__all__ = ["DATASET", "MEASURES", "OFFERED_DATASETS", "OFFERED_MEASURES"]

DATASET: Final[Dataset] = query_dataset(
    code="campaigns.measured_answers",
    label="Answers measured",
    permission=READ,
    model=CampaignResponse,
    organisation=CampaignResponse.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=CampaignResponse.occurred_at,
    joins=(
        QueryJoin(
            Campaign,
            sa.and_(
                Campaign.tenant_id == CampaignResponse.tenant_id,
                Campaign.id == CampaignResponse.campaign_id,
            ),
        ),
        QueryJoin(
            MarketingCampaign,
            sa.and_(
                MarketingCampaign.tenant_id == Campaign.tenant_id,
                MarketingCampaign.id == Campaign.marketing_campaign_id,
            ),
        ),
    ),
    fields=(
        field("id", CampaignResponse.id, uses=Use.LIST),
        field(
            "at",
            CampaignResponse.occurred_at,
            "Came",
            ColumnType.DATETIME,
            uses=Use.LIST,
        ),
        field("record_kind", sa.literal("campaign"), "Record kind", uses=Use.LIST),
        field("mailing", CampaignResponse.campaign_id, "Mailing id", uses=Use.LIST),
        field(
            "record",
            sa.cast(CampaignResponse.campaign_id, sa.String),
            "Mailing",
            uses=Use.LIST,
        ),
        field("campaign", MarketingCampaign.name, "Campaign", uses=Use.LIST),
    ),
    order=(asc("id"),),
)

MEASURES: Final = (
    Measure(
        "campaigns.mailing_answers",
        "Answers to mailings",
        "Answers received in the days asked to the mailings of a campaign, "
        "split by campaign. Mailings of no campaign are not counted.",
        "campaigns.measured_answers",
        "count",
        "count",
        True,
        person="",
        team="",
        split_by=("campaign",),
    ),
)

#: What the module offers: with no reply taken in, the figure would always be
#: nought, so neither it nor its data is offered.
OFFERED_DATASETS: Final = (DATASET,) if taken_in(ObservationKind.REPLY) else ()
OFFERED_MEASURES: Final = MEASURES if OFFERED_DATASETS else ()
