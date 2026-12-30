"""Installable manifest for managed network inventory."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_network_inventory.definitions import RESOURCES
from dotmac_network_inventory.device_links import ADDRESS, MANAGE, WATCH
from dotmac_network_inventory.ends import PORT_USE
from dotmac_network_inventory.masts import standing
from dotmac_network_inventory.models import TENANT_TABLES
from dotmac_network_inventory.places import names_of, place_of

module = module_manifest(
    *RESOURCES,
    extension_points=(
        ExtensionPoint(
            PORT_USE, Check, absent=Absence.STILL_ASKED, asks=(Ask("ask", when="save"),)
        ),
        ExtensionPoint(
            WATCH,
            Partner,
            asks=(Ask("watch", when="save", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            MANAGE,
            Partner,
            asks=(
                Ask(
                    "manage",
                    when="save",
                    writes=True,
                    refusals=(ValueError,),
                    shown="nothing",
                ),
            ),
        ),
        ExtensionPoint(
            ADDRESS,
            Partner,
            asks=(
                Ask("ranges", when="save"),
                Ask("give", when="save", writes=True, refusals=(ValueError,)),
            ),
        ),
    ),
    works_with=("qualification", "network_assurance"),
    contributions=(
        Contribution("qualification.masts", Partner("network_inventory", standing)),
        Contribution(
            "network_assurance.place_of", Partner("network_inventory", place_of)
        ),
        Contribution(
            "network_assurance.names_of", Partner("network_inventory", names_of)
        ),
    ),
    code="network_inventory",
    version="0.1.0a1",
    core=False,
    short_code="netinv",
    migration_prefix="ni",
    migration_branch="network_inventory",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

__all__ = ["module"]
