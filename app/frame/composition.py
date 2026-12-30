"""How an application's list becomes its assembly. One company per installation.

Every module comes with its own declarations. What is here is what only an
application can say and every one says the same: the company's tables only,
which public paths, where files are kept, who writes the settings' history,
where job failures are told and which proxies stand in front.
"""

from __future__ import annotations

import dotmac_brand_profiles
import dotmac_files
import dotmac_staff_workspace
import dotmac_ui
from dotmac_brand_profiles.assets import PUBLIC_PATHS as BRAND_PUBLIC_PATHS
from dotmac_durable_timers.health import HEALTH_SINK_PROVIDER_KEY, LoggingHealthSink
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec, RequestEvidenceConfigurationV1
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.brand_identity import THEME_PATH
from dotmac_kernel.config import settings
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection, supported_plane_sets
from dotmac_kernel.prerequisites import KERNEL_LINEAGE_BINDINGS
from dotmac_kernel.request_evidence import TrustedProxyPolicy
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_surfaces import BrowserCapabilityProvision
from dotmac_settings_admin.audit_seam import configure_audit_writer

from app.frame.application import Application
from app.frame.migrations import require_written


def _request_evidence() -> RequestEvidenceConfigurationV1 | None:
    """The proxies this installation states; none stated leaves request evidence
    off, and production then refuses to start."""
    declared = settings.trusted_proxy_networks.strip()
    if not declared:
        return None
    return RequestEvidenceConfigurationV1(
        trusted_proxies=TrustedProxyPolicy.from_declaration(declared)
    )


def assembly_of(application: Application) -> ProductAssemblySpec:
    configure_audit_writer(write_audit_event)
    dotmac_files.install_local_storage(
        settings.files_storage_dir, restored_copy=settings.files_restored_copy_dir
    )
    modules = application.modules()
    off = settings.disabled_feature_set if application.reads_disabled_features else ()
    return ProductAssemblySpec(
        name=application.name,
        modules=modules,
        # of a module that offers the choice, the company's tables only: no
        # operator console and no platform tables of its own
        module_planes=tuple(
            ModulePlaneSelection(module=module.code, planes=(ModulePlane.TENANT,))
            for module in modules
            if isinstance(module, ModuleManifest)
            and len(supported_plane_sets(module)) > 1
        ),
        platform_surface_enabled=False,
        prerequisite_bindings=(
            *KERNEL_LINEAGE_BINDINGS,
            *(promise for block in application.blocks for promise in block.promises),
        ),
        migration_config=require_written(application),
        setting_defaults=application.setting_defaults,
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
            product_defaults=dotmac_brand_profiles.BrandDefaults(
                display_name=application.title
            )
        ),
        public_route_paths=BRAND_PUBLIC_PATHS,
        providers={HEALTH_SINK_PROVIDER_KEY: LoggingHealthSink()},
        startup_checks=(dotmac_staff_workspace.rate_limit_startup_check(),),
        web_enabled=settings.web_enabled,
        api_documentation=environment_api_documentation_policy(),
        request_evidence=_request_evidence(),
        disabled_modules=frozenset(off),
    )


__all__ = ["assembly_of"]
