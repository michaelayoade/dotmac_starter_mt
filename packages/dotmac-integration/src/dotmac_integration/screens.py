"""The integration module with its connection page and connection test.

An application with a staff area composes this ``module`` in place of
:data:`dotmac_integration.manifest.module` (the same module, the same code and
rights), together with ``durable_timers``, whose worker runs the test. The plain
manifest stays without a web surface for the deployments that have no staff.
"""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_integration.callbacks import router as callback_router
from dotmac_integration.connection_test import ConnectionTestArgs
from dotmac_integration.differences import DIFFERENCES_COLUMNS, DIFFERENCES_LIST
from dotmac_integration.held_calls import MAX_HELD_BODY
from dotmac_integration.manifest import module as core
from dotmac_integration.visitor_pages import VISITOR_PAGES
from dotmac_integration.visitors import router as visitor_router
from dotmac_integration.web import router, template_dir
from dotmac_integration.work_search import router as work_search_router

CONNECTION_TEST = TaskSpec(
    code="connection_test",
    reaches_outside=True,
    handler="dotmac_integration.connection_test:run",
    args_model=ConnectionTestArgs,
    mode="own_session",
    max_attempts=1,
    soft_limit_seconds=150,
    hard_limit_seconds=180,
    safe_to_repeat=True,  # it only reads
    description="Read once from the other side with the stored password.",
)

STAFF_SURFACE = WebSurfaceContribution(
    code="staff",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code="integration.connections",
            region="primary",
            label=None,
            route_name="list",
            order=95,
        ),
        WebNavItem(
            code="integration.differences",
            region="primary",
            label=None,
            route_name="differences",
            order=96,
        ),
    ),
    pages=(
        WebPage("list", LocalizedText("integration.page.list", "Connections")),
        WebPage("new_form", LocalizedText("integration.page.new", "New connection")),
        WebPage("detail", LocalizedText("integration.page.detail", "Connection")),
        WebPage(
            "differences",
            LocalizedText("integration.page.differences", "Differing records"),
        ),
    ),
    templates=TemplatePackage(namespace="integration", root=template_dir()),
    supported_ui_contract_versions=frozenset({1}),
)

# The declared list's pages go on the same surface, before the connection's own
# routes, so its address is not read as a connection's.
_DECLARED = core.web_surfaces
STAFF_SURFACE = replace(
    STAFF_SURFACE,
    routers=(*(r for s in _DECLARED for r in s.routers), *STAFF_SURFACE.routers),
    navigation=(
        *STAFF_SURFACE.navigation,
        *(n for s in _DECLARED for n in s.navigation),
    ),
    pages=(*STAFF_SURFACE.pages, *(x for s in _DECLARED for x in s.pages)),
)

module = replace(
    core,
    web_surfaces=(STAFF_SURFACE,),
    # a list needs its page, so it comes with the pages
    lists=(*core.lists, DIFFERENCES_LIST),
    column_catalogues=(*core.column_catalogues, DIFFERENCES_COLUMNS),
    open_pages=(
        OpenPage(
            "GET",
            "/api/integrations/callbacks/{key}",
            "A provider calls; the key in the address is its only credential",
            per_address=(600, 60),
            uncounted="allow",
        ),
        OpenPage(
            "POST",
            "/api/integrations/callbacks/{key}",
            "A provider calls; the key in the address is its only credential",
            per_address=(600, 60),
            max_bytes=MAX_HELD_BODY,
            form="address_key",
            uncounted="allow",
        ),
        *VISITOR_PAGES,
    ),
    api_routers=(
        *core.api_routers,
        callback_router,
        visitor_router,
        work_search_router,
    ),
    tasks=(*core.tasks, CONNECTION_TEST),
)

__all__ = ["CONNECTION_TEST", "STAFF_SURFACE", "module"]
