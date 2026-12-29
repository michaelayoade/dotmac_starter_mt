"""The list and record pages as a part of their own: `pages_module`.

An app that brings its own people and sign-in (``ProductAssemblySpec.
person_source``) composes this in place of ``module``: the home, search, Quick
View and the shared list pages, with no identity provider, no sign-in of ours
and no user administration.

It is the SAME module, code ``staff_workspace``, composed in part: the rights,
words, saved column choices and audit lines are one and the same, and composing
it beside ``module`` is refused as a duplicate. ``manifest.module`` is built
from the pieces declared here, so the two cannot drift.
"""

from __future__ import annotations

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_pages import SettingsExempt
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_staff_workspace import page_drawers as _drawers  # noqa: F401 -- registers
from dotmac_staff_workspace import page_settings, start_pages
from dotmac_staff_workspace.home_routes import router as home_router
from dotmac_staff_workspace.list_ops import AUDIT_ACTIONS
from dotmac_staff_workspace.list_ops import router as list_router
from dotmac_staff_workspace.list_words import declared_words
from dotmac_staff_workspace.page_words import WORDS as PAGE_TYPE_WORDS
from dotmac_staff_workspace.web import router as web_router
from dotmac_staff_workspace.web import template_dir

PAGES_SURFACE = WebSurfaceContribution(
    code="staff",
    facet="staff_admin",
    routers=(web_router, list_router, home_router, start_pages.router),
    templates=TemplatePackage(namespace="staff_workspace", root=template_dir()),
    supported_ui_contract_versions=frozenset({1}),
    pages=(
        WebPage("home", LocalizedText("staff_workspace.home", "Home")),
        WebPage("search", LocalizedText("staff_workspace.search", "Search")),
        WebPage("peek", LocalizedText("staff_workspace.peek", "Quick view")),
        *start_pages.WEB_PAGES,
    ),
    navigation=start_pages.NAVIGATION,
)
ACCESS_PERMISSION = PermissionSpec(
    code="staff_workspace.access",
    description="Open the staff workspace: landing, search and Quick View.",
    default_roles=("agent", "supervisor", "admin", "staff"),
    way_in=True,
)
WORDS_EXEMPT = SettingsExempt("wording", "staff_workspace.words", "words_page")
#: What the change history calls the list pages' entries.
AUDIT_WORDS = audit_words(
    {
        "list.export": "List exported",
        # Lines written before the Kernel wrote its own.
        "staff_workspace.list.export": "List exported",
        "staff_workspace.list.bulk": "Several records changed",
        "staff_workspace.list.columns": "List columns changed",
        "list": "List",
    }
)
MODULE_NAME = LocalizedText("staff_workspace.module_name", "Menu and search")
#: What the pages CALL: the bulk confirmation ledger, the audit and settings.
RUNTIME_REQUIRES = (
    "idempotency_ledger.v1",
    "tenant_audit_log.v1",
    "tenant_settings.v1",
)

pages_module = ModuleManifest(
    # Literals: the allocation ledger reads them without importing.
    code="staff_workspace",
    version="0.1.0a1",
    settings_exempt=(WORDS_EXEMPT,),
    web_surfaces=(PAGES_SURFACE,),
    permissions=[
        ACCESS_PERMISSION,
        page_settings.PERMISSION,
        *start_pages.PERMISSIONS,
    ],
    column_catalogues=start_pages.CATALOGUES,
    setting_domains=("pages",),
    settings_pages=(page_settings.SETTINGS_PAGE,),
    settings_groups=(page_settings.SETTINGS_GROUP,),
    jobs=page_settings.JOBS,
    words=(
        *page_settings.SETTINGS_WORDS,
        *AUDIT_WORDS,
        MODULE_NAME,
        *declared_words(),
        *PAGE_TYPE_WORDS.values(),
        *start_pages.WORDS,
    ),
    audit_actions=list(AUDIT_ACTIONS),
    runtime_requires=RUNTIME_REQUIRES,
    core=False,
)

__all__ = ["pages_module"]
