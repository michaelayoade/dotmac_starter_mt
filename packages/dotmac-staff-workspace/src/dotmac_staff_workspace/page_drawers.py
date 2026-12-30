"""Gives the Kernel's declared page types their drawing."""

from __future__ import annotations

from dotmac_kernel.page_types import register_page_drawer

from dotmac_staff_workspace import (
    dashboards,
    map_pages,
    planning_pages,
    reports,
    steps,
)

register_page_drawer("dashboard", dashboards.get, dashboards.post)
register_page_drawer("report", reports.get, reports.post)
register_page_drawer("steps", steps.get, steps.post)
register_page_drawer("map", map_pages.get, map_pages.post)
register_page_drawer("planning", planning_pages.get, planning_pages.post)
