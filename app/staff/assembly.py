"""The staff application: company and staff administration and nothing else.

Every module comes with its own declarations. What is here is what only an
application can say: which modules, which planes, which public paths, where
files are kept, who writes the settings' history, where job failures are told
and which proxies stand in front. Nothing is taken from the reference or the
example application.

First start, on the server: migrate with ``app/staff/alembic.ini``, then
``python -m dotmac_staff_workspace.signin.first_administrator`` with
``--assembly app.staff.assembly:assembly``. Jobs run in a second process,
``python -m dotmac_durable_timers.run`` with the same assembly.
"""

from __future__ import annotations

from pathlib import Path

import dotmac_brand_profiles
import dotmac_files
import dotmac_numbering.manifest
import dotmac_party.manifest
import dotmac_records
import dotmac_settings_admin
import dotmac_settings_admin.history
import dotmac_staff_workspace
import dotmac_ui
from dotmac_brand_profiles.assets import PUBLIC_PATHS as BRAND_PUBLIC_PATHS
from dotmac_durable_timers.health import HEALTH_SINK_PROVIDER_KEY, LoggingHealthSink
from dotmac_durable_timers.manifest import module as durable_timers
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec, RequestEvidenceConfigurationV1
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.brand_identity import THEME_PATH
from dotmac_kernel.calendar_web import calendar_module
from dotmac_kernel.config import settings
from dotmac_kernel.places_web import places_modules
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.prerequisites import (
    KERNEL_LINEAGE_BINDINGS,
    TENANT_RECORD_FILES_V1,
    PrerequisiteBinding,
)
from dotmac_kernel.request_evidence import TrustedProxyPolicy
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_surfaces import BrowserCapabilityProvision
from dotmac_settings_admin.audit_seam import configure_audit_writer

configure_audit_writer(write_audit_event)
dotmac_files.install_local_storage(
    settings.files_storage_dir, restored_copy=settings.files_restored_copy_dir
)


def _request_evidence() -> RequestEvidenceConfigurationV1 | None:
    """The proxies this installation states; none stated leaves request evidence
    off, and production then refuses to start."""
    declared = settings.trusted_proxy_networks.strip()
    if not declared:
        return None
    return RequestEvidenceConfigurationV1(
        trusted_proxies=TrustedProxyPolicy.from_declaration(declared)
    )


assembly = ProductAssemblySpec(
    name="dotmac_staff",
    modules=[
        dotmac_staff_workspace.module,
        dotmac_settings_admin.module,
        dotmac_settings_admin.history.module,
        dotmac_brand_profiles.module,
        durable_timers,
        dotmac_files.module,
        dotmac_records.module,
        dotmac_party.manifest.module,
        dotmac_numbering.manifest.module,
        # the screens of the kernel's own tables
        *places_modules(),
        calendar_module(),
    ],
    # one company: no operator console and no platform tables of its own
    module_planes=tuple(
        ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
        for code in ("brand_profiles", "durable_timers", "files", "numbering")
    ),
    platform_surface_enabled=False,
    prerequisite_bindings=(
        *KERNEL_LINEAGE_BINDINGS,
        PrerequisiteBinding(
            prerequisite=TENANT_RECORD_FILES_V1.name,
            provider_revision="fi_0008_record_files",
            provider_owner="files",
        ),
    ),
    migration_config=Path(__file__).with_name("alembic.ini"),
    surface_selection=SELECT_ALL,
    list_page_handler=dotmac_staff_workspace.list_page_handler,
    record_page_handler=dotmac_staff_workspace.record_page_handler,
    web_facets=(dotmac_staff_workspace.staff_facet(),),
    authentication_profiles=(dotmac_staff_workspace.STAFF_SESSION,),
    browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
    ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
    packaged_static_dirs=(dotmac_ui.static_dir(),),
    packaged_template_dirs=(dotmac_ui.template_dir(),),
    stylesheets=(dotmac_ui.stylesheet_url(), THEME_PATH),
    branding=dotmac_brand_profiles.brand_source(
        product_defaults=dotmac_brand_profiles.BrandDefaults(display_name="Staff")
    ),
    public_route_paths=BRAND_PUBLIC_PATHS,
    providers={HEALTH_SINK_PROVIDER_KEY: LoggingHealthSink()},
    startup_checks=(dotmac_staff_workspace.rate_limit_startup_check(),),
    web_enabled=settings.web_enabled,
    api_documentation=environment_api_documentation_policy(),
    request_evidence=_request_evidence(),
    disabled_modules=frozenset(settings.disabled_feature_set),
)

__all__ = ["assembly"]
