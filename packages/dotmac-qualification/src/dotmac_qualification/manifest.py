"""Installable declaration for coverage and qualification."""

from dotmac_kernel.contributions import Ask, Contribution, ExtensionPoint, Partner
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PLACES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_qualification import record_kinds as _record_kinds
from dotmac_qualification.answers import MASTS, ForCustomers, ForSales
from dotmac_qualification.build_for import BuildFor
from dotmac_qualification.definitions import PROJECTS_POINT, RESOURCES
from dotmac_qualification.models import TENANT_TABLES
from dotmac_qualification.open_page import OPEN
from dotmac_qualification.settings import SPECS

_SETTINGS = "qualification.settings.manage"
_TITLE = LocalizedText("qualification.settings_title", "Coverage")

module = module_manifest(
    *RESOURCES,
    code="qualification",
    link_purposes=(OPEN,),
    version="0.1.0a2",
    core=False,
    short_code="qual",
    migration_prefix="qu",
    migration_branch="qualification",
    tables=TENANT_TABLES,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        PLACES_V1.name,
    ),
    works_with=("customers", "network_inventory", "sales", "fiber_plant"),
    extension_points=(
        ExtensionPoint(MASTS, Partner),
        ExtensionPoint(
            PROJECTS_POINT,
            Partner,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
    ),
    contributions=(
        Contribution("sales.coverage", Partner("qualification", ForSales())),
        Contribution(
            "fiber_plant.build_requests", Partner("qualification", BuildFor())
        ),
        Contribution("customers.coverage", Partner("qualification", ForCustomers())),
    ),
    setting_domains=("qualification",),
    permissions=(
        *_record_kinds.RIGHTS,
        # administrator only by default: the page is new
        PermissionSpec(
            _SETTINGS, "See and change coverage distances.", default_roles=("admin",)
        ),
    ),
    settings_groups=(SettingsGroup("qualification", _TITLE, order=72),),
    settings_pages=(
        SettingsPageSpec(
            code="qualification.distances",
            title=_TITLE,
            group="qualification",
            fields=(
                *(
                    SettingsField(
                        "qualification", spec.key, "number", section="distances"
                    )
                    for spec in SPECS
                ),
                # the kernel's setting of the open page link's life
                SettingsField(
                    "auth",
                    "access_link_qualification_open_days",
                    "number",
                    section="distances",
                ),
            ),
            sections=(
                SettingsSection(
                    "distances",
                    LocalizedText("qualification.distances", "Distances"),
                ),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
)

__all__ = ["module"]
