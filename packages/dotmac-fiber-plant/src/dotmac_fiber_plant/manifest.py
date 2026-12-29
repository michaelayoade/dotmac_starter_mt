"""Installable manifest for Fiber Plant."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_fiber_plant import record_kinds as _record_kinds
from dotmac_fiber_plant.definitions import RESOURCES
from dotmac_fiber_plant.installs import BUILD_FOR
from dotmac_fiber_plant.models import TENANT_TABLES
from dotmac_fiber_plant.plant_changes import APPROVAL_POINT
from dotmac_fiber_plant.pon_ends import FibreEnds
from dotmac_fiber_plant.reach import (
    MEASURE_POINT,
    ResellerAnswer,
    SalesAnswer,
    own_measure,
)
from dotmac_fiber_plant.settings import (
    CABINET_REACH_M,
    CHANGE_APPROVAL,
    FIBER_DOMAIN,
    INSTALL_WEAKEST_DBM,
    STRAND_COLOURS,
)

_TITLE = LocalizedText("fiber_plant.settings.title", "Coverage")
_GROUP = LocalizedText("fiber_plant.settings.group", "Fibre")

module = module_manifest(
    *RESOURCES,
    code="fiber_plant",
    version="0.2.0a1",
    core=False,
    short_code="fiber",
    migration_prefix="fp",
    migration_branch="fiber_plant",
    tables=TENANT_TABLES,
    permissions=_record_kinds.RIGHTS,
    words=(_TITLE, _GROUP),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    works_with=("sales", "reseller_management", "approvals", "pon_access"),
    links=(
        LinkRef(
            "dotmac_fiber_plant.approval_link:module", ("fiber_plant", "approvals")
        ),
    ),
    setting_domains=(str(FIBER_DOMAIN),),
    settings_groups=(SettingsGroup("fiber_plant", _GROUP, order=71),),
    settings_pages=(
        SettingsPageSpec(
            code="fiber_plant.coverage",
            title=_TITLE,
            group="fiber_plant",
            fields=(
                SettingsField(
                    str(FIBER_DOMAIN),
                    CABINET_REACH_M.key,
                    "number",
                    section="reach",
                    checks=(),
                ),
                SettingsField(
                    str(FIBER_DOMAIN),
                    STRAND_COLOURS.key,
                    "text",
                    section="reach",
                    checks=(),
                ),
                SettingsField(
                    str(FIBER_DOMAIN),
                    CHANGE_APPROVAL.key,
                    "switch",
                    section="reach",
                    guards=True,
                    checks=(("fiber_plant.plant_change.change",),),
                ),
                SettingsField(
                    str(FIBER_DOMAIN),
                    INSTALL_WEAKEST_DBM.key,
                    "number",
                    section="reach",
                    checks=(("fiber_plant.fibre_test.change",),),
                    guards=True,
                ),
            ),
            sections=(SettingsSection("reach", _TITLE),),
            read="fiber_plant.splitter_port.read",
            manage="fiber_plant.splitter_port.change",
        ),
    ),
    extension_points=(
        ExtensionPoint(
            APPROVAL_POINT,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(MEASURE_POINT, Partner),
        ExtensionPoint(
            BUILD_FOR,
            Partner,
            # only what the person may read on that record's page is offered
            asks=(Ask("offered", when="save", shown="own_right"),),
        ),
    ),
    contributions=(
        Contribution("sales.coverage", Partner("fiber_plant", SalesAnswer())),
        Contribution(
            "reseller_management.coverage",
            Partner("fiber_plant", ResellerAnswer()),
        ),
        # fall back: our own measure, where nothing else measures
        Contribution(MEASURE_POINT, Partner("fiber_plant", own_measure)),
        Contribution("pon_access.fibre_ends", Partner("fiber_plant", FibreEnds())),
    ),
)
__all__ = ["module"]
