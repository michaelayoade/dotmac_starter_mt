"""Brand Profiles starts in a REAL `create_app`: pages, groups, public paths.

Run on every supported FastAPI generation (the lock pins 0.115; v2 runs 0.140).
"""

from __future__ import annotations

import dotmac_ui
from dotmac_brand_profiles import module as brand_module
from dotmac_brand_profiles.assets import PUBLIC_PATHS
from dotmac_kernel import ProductAssemblySpec, create_app
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.settings_pages import SettingsPageError
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
)

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS


def spec(**extra) -> ProductAssemblySpec:
    return ProductAssemblySpec(
        name="brand-boot",
        surface_selection=SELECT_ALL,
        prerequisite_bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        modules=[brand_module],
        module_planes=(
            ModulePlaneSelection(module="brand_profiles", planes=(ModulePlane.TENANT,)),
        ),
        platform_surface_enabled=False,
        api_documentation=api_documentation_policy("development"),
        ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
        web_facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("layouts/admin.html"),
                authentication_profile="tenant_staff_session",
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="tenant_staff_session",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(
                    cookie_name="access_token", cookie_path="/"
                ),
                security_plane=BrowserSecurityPlane.TENANT,
            ),
        ),
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        packaged_static_dirs=(dotmac_ui.static_dir(),),
        packaged_template_dirs=(dotmac_ui.template_dir(),),
        **extra,
    )


def test_brand_profiles_starts_with_its_pages_groups_and_public_paths() -> None:
    app = create_app(spec(public_route_paths=PUBLIC_PATHS))
    served = {r.path for r in iter_effective_routes(app.routes)}
    assert PUBLIC_PATHS <= served
    assert {
        "/admin/settings/brand/organisation",
        "/admin/settings/brand/branding",
        "/admin/settings/brand/of/{brand}",
    } <= served
    groups = {g.code for g in app.state.settings_groups}
    assert {"organisation", "branding"} <= groups
    assert {p.code for p in app.state.settings_page_registry.pages()} >= {
        "brand.organisation",
        "brand.branding",
    }


def test_the_public_paths_are_off_until_the_assembly_opts_in() -> None:
    import pytest
    from dotmac_kernel.public_routes import PublicRouteError

    with pytest.raises(PublicRouteError, match="has not opted in"):
        create_app(spec())


def test_the_start_refuses_when_the_surface_declares_no_pages() -> None:
    import dataclasses

    import pytest

    bare_surface = dataclasses.replace(
        brand_module.web_surfaces[0], pages=(), navigation=()
    )
    bare = dataclasses.replace(brand_module, web_surfaces=(bare_surface,))
    with pytest.raises(SettingsPageError, match="is not a page of module"):
        create_app(
            dataclasses.replace(spec(public_route_paths=PUBLIC_PATHS), modules=[bare])
        )


def test_the_brand_pages_have_no_menu_entries_of_their_own() -> None:
    """Settings is the one entry; Organisation and Branding are groups inside it."""
    assert brand_module.web_surfaces[0].navigation == ()
    assert {p.code for p in brand_module.settings_pages} == {
        "brand.organisation",
        "brand.branding",
    }
