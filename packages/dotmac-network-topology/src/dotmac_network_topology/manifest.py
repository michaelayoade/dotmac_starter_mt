"""Installable manifest for Network Topology."""

from dotmac_kernel.contributions import (
    Ask,
    Check,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_network_topology.behind import Links, behind
from dotmac_network_topology.definitions import RESOURCES
from dotmac_network_topology.feeds import FEEDS
from dotmac_network_topology.models import TENANT_TABLES
from dotmac_network_topology.paths import Paths
from dotmac_network_topology.ports import port_use
from dotmac_network_topology.reported import NEIGHBOURS

module = module_manifest(
    *RESOURCES,
    code="network_topology",
    version="0.2.0a1",
    core=False,
    works_with=("network_inventory", "network_observability", "network_assurance"),
    contributions=(
        Contribution(
            "network_inventory.port_use",
            Check("network_topology", port_use),
            lets_see=LetsSee(
                (
                    "network_topology.network_link.left_ref",
                    "network_topology.network_link.right_ref",
                ),
                "Who retires a port sees why it cannot be done.",
            ),
        ),
        Contribution("network_assurance.behind", Partner("network_topology", behind)),
        Contribution("network_assurance.links", Partner("network_topology", Links())),
        Contribution(
            "network_observability.paths", Partner("network_topology", Paths())
        ),
    ),
    extension_points=(
        # read from the equipment, kept as proposed links
        ExtensionPoint(
            FEEDS,
            Partner,
            asks=(
                Ask(
                    "proposals", when="job", shown="asker:network_topology.network_link"
                ),
            ),
        ),
        ExtensionPoint(
            NEIGHBOURS,
            Partner,
            asks=(
                Ask(
                    "neighbours",
                    when="job",
                    shown="asker:network_topology.reported_link",
                ),
            ),
        ),
    ),
    jobs=(
        JobSpec(
            code="read_reported_links",
            handler="dotmac_network_topology.reported:read_reported_links",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=86400,
            hard_limit_seconds=300,
            description="Read the links the devices report, beside the recorded.",
        ),
        JobSpec(
            code="propose_feeds",
            handler="dotmac_network_topology.feeds:propose_feeds",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=86400,
            hard_limit_seconds=300,
            description="Propose which end of a link feeds the other.",
        ),
    ),
    short_code="nettop",
    migration_prefix="nt",
    migration_branch="network_topology",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)
__all__ = ["module"]
