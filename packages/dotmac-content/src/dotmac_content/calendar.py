"""The content calendar: the shared planning page over the posts."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.page_types import Planning, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import WebSurfaceContribution
from fastapi import APIRouter

from dotmac_content.screens import READ, writers

__all__ = ["CALENDAR", "SURFACE"]

CALENDAR: Final = Planning(
    code="content.calendar",
    title=T("content.calendar", "Content calendar"),
    address="/content-calendar",
    read=READ,
    list_code="content.post",
    start="planned_for",
    who="created_by_ref",
    actions=("plan", "ready", "back_to_draft"),
    shown=("title", "campaign_name", "state"),
    people=writers,
    waiting={"state": "draft"},
    left_out=({"state": "archived"},),
)

router = APIRouter(tags=["web"])
page_slot(router, CALENDAR)

SURFACE: Final = WebSurfaceContribution(
    code="calendar",
    facet="staff_admin",
    routers=(router,),
    pages=(CALENDAR.web_page,),
    navigation=(nav_item(CALENDAR, order=60),),
    supported_ui_contract_versions=frozenset({1}),
)
