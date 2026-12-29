"""The reference assembly plus the vendor-only modules. Their rights are
platform rights: no organisation's role is granted any of them."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import dotmac_brand_profiles
from dotmac_commercial_agreements.manifest import module as commercial_agreements
from dotmac_deployment_control.manifest import module as deployment_control
from dotmac_entitlement_allocation.manifest import module as entitlement_allocation
from dotmac_integration.screens import module as integration
from dotmac_kernel.permission_provisioning import RoleGrant, RoleGrantProfile
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_licensing.manifest import module as licensing
from dotmac_platform_health.manifest import module as platform_health
from dotmac_release_catalog.manifest import module as release_catalog
from dotmac_staff_workspace.staff_feed.feed import with_staff
from dotmac_support_access.manifest import module as support_access

from app.assembly import assembly as reference

VENDOR_MODULES = (
    commercial_agreements,
    deployment_control,
    entitlement_allocation,
    licensing,
    platform_health,
    release_catalog,
    support_access,
)

# The connections page, through which every message leaves (the notice of a
# signed order among them). Only what the module says its own rights are for;
# a right that is its own role (nobody holds it until given) is left so.
_grants = tuple(
    RoleGrant(role, permission.code)
    for permission in integration.permissions
    for role in permission.default_roles
    # export and import rights name themselves: no role holds one until given
    if role != permission.code
)

assembly = replace(
    reference,
    migration_config=Path(__file__).with_name("alembic.ini"),
    name="example_control_company",
    # The reference's licence *receiver* feature shares its code with the
    # licence issuer, and an issuer receives no licence of its own.
    modules=[
        # another application's staff; closing on it is off until switched on
        *(
            with_staff(m) if getattr(m, "code", "") == "staff_workspace" else m
            for m in reference.modules
            if getattr(m, "name", "") != "licensing"
        ),
        *VENDOR_MODULES,
        integration,
    ],
    module_planes=(
        *reference.module_planes,
        # the vendor's agreements only: signed agreements are a product's
        ModulePlaneSelection(
            module="commercial_agreements", planes=(ModulePlane.PLATFORM,)
        ),
    ),
    role_grant_profiles=(
        # Without the licence receiver, its right is not declared here.
        *(
            replace(
                profile,
                grants=tuple(
                    g for g in profile.grants if g.permission_code != "licensing.manage"
                ),
            )
            for profile in reference.role_grant_profiles
        ),
        RoleGrantProfile(code="example.control", version=1, grants=_grants),
    ),
    # Its pages stand under /platform, for platform operators only.
    platform_web_modules=reference.platform_web_modules
    | {"deployment_control", "licensing"},
    branding=dotmac_brand_profiles.brand_source(
        product_defaults=dotmac_brand_profiles.BrandDefaults(
            display_name="Example Operator",
            tagline="Control plane, made-up company",
        )
    ),
)

__all__ = ["VENDOR_MODULES", "assembly"]
