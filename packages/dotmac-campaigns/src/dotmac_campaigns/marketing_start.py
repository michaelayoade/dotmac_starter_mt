"""The start page Marketing: what runs, what waits and what came of it. The
company may place any module's parts on it."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.page_types import (
    Bars,
    Card,
    Dashboard,
    Latest,
    nav_item,
    page_slot,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import WebSurfaceContribution
from fastapi import APIRouter

from dotmac_campaigns.marketing_models import READ

__all__ = ["MARKETING_START", "SURFACE"]

_CAMPAIGNS = "campaigns.marketing_campaign"

MARKETING_START: Final = Dashboard(
    code="campaigns.marketing",
    title=T("campaigns.start", "Marketing"),
    address="/marketing",
    read=READ,
    gathers=True,
    parts=(
        Latest(
            "running",
            T("campaigns.start.running", "Running campaigns"),
            _CAMPAIGNS,
            {"status": "active"},
        ),
        Card(
            "drafts",
            T("campaigns.start.drafts", "Campaigns in draft"),
            _CAMPAIGNS,
            {"status": "draft"},
        ),
        Bars(
            "statuses",
            T("campaigns.start.statuses", "Campaigns by status"),
            _CAMPAIGNS,
            "status",
        ),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, MARKETING_START)

SURFACE: Final = WebSurfaceContribution(
    code="marketing",
    facet="staff_admin",
    routers=(router,),
    pages=(MARKETING_START.web_page,),
    navigation=(nav_item(MARKETING_START, order=59),),
    supported_ui_contract_versions=frozenset({1}),
)
