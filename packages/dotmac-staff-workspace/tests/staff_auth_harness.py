"""A minimal composed app: staff_auth mounted on a `staff_admin` facet at /admin.

The facet's landing page is a tiny guarded route owned by this test module, so
"signed in" is observable. The assembly mirrors what a product (Sub v2) will
declare: facet, tenant cookie profile, entry/login/logout routes.
"""

from __future__ import annotations

from pathlib import Path

import dotmac_settings_admin.specs  # noqa: F401  registers the `display` setting specs every cookie page reads
import dotmac_staff_workspace
import dotmac_ui
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permission_provisioning import (
    RoleDefinition,
    RoleGrant,
    RoleGrantProfile,
)
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    IDENTITY_ADMIN_V1,
    OUTBOX_RELAY_V1,
    ROLE_RIGHTS_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SETTINGS_V1,
    PrerequisiteBinding,
)
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION, require_web_permission
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    LocalizedText,
    NavigationRegion,
    TemplatePackage,
    TemplateRef,
    WebFacetMount,
    WebPage,
    WebRouteRef,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

ACCESS = "staff_auth_probe.access"
COOKIE = "access_token"

_probe = APIRouter(tags=["web"])
_TEMPLATES = Path(__file__).resolve().parent / "probe_templates"


@_probe.get("/home", name="home")
def home(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> HTMLResponse:
    return render(request, "staff_auth_probe/home.html", {"who": str(party.email)})


probe_module = ModuleManifest(
    code="staff_auth_probe",
    version="0.0.1",
    permissions=(
        PermissionSpec(code=ACCESS, description="Enter the probe staff facet."),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="home",
            facet="staff_admin",
            routers=(_probe,),
            templates=TemplatePackage(namespace="staff_auth_probe", root=_TEMPLATES),
            pages=(
                WebPage(
                    route_name="home",
                    title=LocalizedText("probe.home", "Probe home"),
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    core=False,
)

PREREQUISITES = (
    PrerequisiteBinding(
        prerequisite=IDEMPOTENCY_LEDGER_V1.name,
        provider_revision="0018_idempotency_one_owner",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=OUTBOX_RELAY_V1.name,
        provider_revision="0037_definer_search_path_pg_temp",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=TENANT_AUDIT_LOG_V1.name,
        provider_revision="0029_audit_history_shape",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=ROLE_RIGHTS_V1.name,
        provider_revision="0067_role_rights",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=IDENTITY_ADMIN_V1.name,
        provider_revision="0025_session_provenance",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=TENANT_SETTINGS_V1.name,
        provider_revision="0021_setting_scope_alignment",
        provider_owner="kernel",
    ),
)

assembly = ProductAssemblySpec(
    prerequisite_bindings=PREREQUISITES,
    startup_checks=(dotmac_staff_workspace.rate_limit_startup_check(),),
    name="staff_auth_probe",
    # The shared templates and styles every cookie page extends: without them
    # the database tests render nothing (and skip unseen without TEST_* URLs).
    packaged_template_dirs=(dotmac_ui.template_dir(),),
    packaged_static_dirs=(dotmac_ui.static_dir(),),
    surface_selection=SELECT_ALL,
    modules=[dotmac_staff_workspace.module, probe_module],
    # The module declares a list (rights of roles): the shared pages draw it.
    list_page_handler=dotmac_staff_workspace.list_page_handler,
    record_page_handler=dotmac_staff_workspace.record_page_handler,
    role_definitions=(RoleDefinition("admin"), RoleDefinition("agent")),
    role_grant_profiles=(
        RoleGrantProfile(
            code="probe.roles",
            version=1,
            grants=(RoleGrant("admin", ACCESS),),
        ),
    ),
    web_enabled=True,
    api_documentation=environment_api_documentation_policy(),
    web_facets=(
        WebFacetMount(
            code="staff_admin",
            url_prefix="/admin",
            shell=TemplateRef("layouts/admin.html"),  # nosec B604
            authentication_profile="tenant_staff_session",
            admission_permission=ACCESS,
            navigation_regions=(NavigationRegion("primary"),),
            entry_routes=(
                WebRouteRef("staff_workspace", "signin", "login_page"),
                WebRouteRef("staff_workspace", "signin", "login_submit"),
                WebRouteRef("staff_workspace", "signin", "logout"),
            ),
            login_route=WebRouteRef("staff_workspace", "signin", "login_page"),
            landing_route=WebRouteRef("staff_auth_probe", "home", "home"),
            logout_route=WebRouteRef("staff_workspace", "signin", "logout"),
        ),
    ),
    authentication_profiles=(
        AuthenticationProfileBinding(
            code="tenant_staff_session",
            provider=TENANT_COOKIE_AUTHENTICATION,
            session=BrowserSessionPolicy(cookie_name=COOKIE, cookie_path="/"),
            security_plane=BrowserSecurityPlane.TENANT,
        ),
    ),
)
