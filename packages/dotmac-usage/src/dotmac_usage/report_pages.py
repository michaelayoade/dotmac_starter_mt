"""Use per day, added up by the database: the numbers a chart of days needs."""

from __future__ import annotations

from dotmac_kernel.page_types import Dashboard, Report, Series, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter

_SHOWN = (
    "day",
    "in_bytes",
    "out_bytes",
    "total_bytes",
    "unclear_bytes",
    "unread_stretches",
)

PAGE = Report(
    code="usage_reports.use_per_day",
    title=LocalizedText("usage.use_per_day", "Use per day"),
    address="/usage/use-per-day",
    read="usage.usage_day.read",
    data="usage.usage_day",
    columns=_SHOWN,
    filters=("day", "customer_id"),
    totals=(
        "in_bytes",
        "out_bytes",
        "total_bytes",
        "unclear_bytes",
        "unread_stretches",
    ),
    group_by="day",
)

#: A bar for each day, by the framework's chart over time. A day with no report
#: is unknown, never nothing.
CHART = Dashboard(
    code="usage_reports.days",
    title=LocalizedText("usage.days_chart", "Use by day, as bars"),
    address="/usage/days",
    read="usage.usage_day.read",
    parts=(
        Series(
            "use_per_day",
            LocalizedText("usage.use_per_day", "Use per day"),
            "usage.usage_day",
            over="day",
            per="day",
            total="total_bytes",
            unknown=True,
        ),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, PAGE)
page_slot(router, CHART)

SURFACE = WebSurfaceContribution(
    code="usage_reports",
    facet="staff_admin",
    routers=(router,),
    pages=(PAGE.web_page, CHART.web_page),
    navigation=(nav_item(PAGE, order=310), nav_item(CHART, order=311)),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["CHART", "PAGE", "SURFACE"]
