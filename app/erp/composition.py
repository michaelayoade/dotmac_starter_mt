"""How a list of blocks becomes the application. One company per installation.

What every small application says the same way (proxies, design system, brand,
sign-in, sign-in limits, file storage) is taken from ``app.staff.assembly``, not
written again. What the ERP says itself: its name, modules, version folders and
database promises.

``DISABLED_FEATURES`` is not read: a word in the server's file would take a
module with open work or money away past the guards of the page Modules.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import dotmac_brand_profiles
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.modules import AnyManifest, ModuleManifest
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection, supported_plane_sets

from app.erp.blocks import Block, added
from app.erp.migration_bindings import ERP_PREREQUISITE_BINDINGS
from app.staff.assembly import assembly as staff

NAME = "dotmac_erp"


def modules_of(blocks: Iterable[Block]) -> list[AnyManifest]:
    """The staff application's list, then the blocks'. The links are not in it."""
    return [*staff.modules, *added(blocks)]


def erp_of(blocks: Iterable[Block], *, migration_config: Path) -> ProductAssemblySpec:
    modules = modules_of(blocks)
    return replace(
        staff,
        name=NAME,
        modules=modules,
        # of a module that offers the choice, the company's tables only
        module_planes=tuple(
            ModulePlaneSelection(module=module.code, planes=(ModulePlane.TENANT,))
            for module in modules
            if isinstance(module, ModuleManifest)
            and len(supported_plane_sets(module)) > 1
        ),
        prerequisite_bindings=ERP_PREREQUISITE_BINDINGS,
        migration_config=migration_config,
        branding=dotmac_brand_profiles.brand_source(
            product_defaults=dotmac_brand_profiles.BrandDefaults(display_name="ERP")
        ),
        disabled_modules=frozenset(),
    )


__all__ = ["NAME", "erp_of", "modules_of"]
