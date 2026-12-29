"""Public surface of `dotmac-staff-workspace` (module code `staff_workspace`).

The staff workspace, staff sign-in (`signin`) and access administration
(`access`), composed by the one `module` manifest. An app with its own people
and sign-in composes ``pages_module`` instead (``pages.py``). The assembly
declares workspaces, placement, the record-kind table, Quick View loaders and search
providers in a `WorkspaceConfig` and calls `install_workspace` once, after
`mount_web_surfaces`; it lists `rate_limit_startup_check` among its startup
checks. An app with no staff facet of its own takes `staff_facet` and
`STAFF_SESSION`.
"""

from typing import Final

from dotmac_staff_workspace.access.roles import (
    register_sod_pairs,
    registered_sod_pairs,
    sod_warnings,
    validate_composition,
)
from dotmac_staff_workspace.app_page import (
    AppPage,
    SignInRenewal,
    app_template_dir,
    install_app_page,
    module_entries,
)
from dotmac_staff_workspace.config import (
    ListAction,
    SearchHit,
    SearchProvider,
    WorkspaceConfig,
    match_rank,
)
from dotmac_staff_workspace.facet import STAFF_SESSION, staff_facet
from dotmac_staff_workspace.install import install_workspace
from dotmac_staff_workspace.list_routes import list_page_handler
from dotmac_staff_workspace.manifest import module
from dotmac_staff_workspace.pages import pages_module
from dotmac_staff_workspace.record_routes import record_page_handler
from dotmac_staff_workspace.signin.startup import rate_limit_startup_check
from dotmac_staff_workspace.staff_access_calls import staff_access

__version__: Final[str] = "0.1.0a1"

__all__ = [
    "STAFF_SESSION",
    "AppPage",
    "ListAction",
    "SearchHit",
    "SearchProvider",
    "SignInRenewal",
    "WorkspaceConfig",
    "__version__",
    "app_template_dir",
    "install_app_page",
    "install_workspace",
    "list_page_handler",
    "match_rank",
    "module",
    "module_entries",
    "pages_module",
    "rate_limit_startup_check",
    "record_page_handler",
    "register_sod_pairs",
    "registered_sod_pairs",
    "sod_warnings",
    "staff_access",
    "staff_facet",
    "validate_composition",
]
