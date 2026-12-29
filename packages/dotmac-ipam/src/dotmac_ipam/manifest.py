"""Installable manifest for the tenant-only IPAM owner."""

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_ipam.acts import HOLDERS
from dotmac_ipam.contracts import OUTBOX_EVENT_TYPES
from dotmac_ipam.definitions import RELATIONS, RESOURCES
from dotmac_ipam.device_link import DeviceAddresses
from dotmac_ipam.models import TENANT_TABLES

module = module_manifest(
    *RESOURCES,
    extension_points=(
        ExtensionPoint(
            HOLDERS,
            Partner,
            asks=(
                Ask("choices", when="save"),
                Ask("customer", when="save"),
                Ask("names", when="page"),
            ),
        ),
    ),
    relations=RELATIONS,
    works_with=("network_inventory",),
    contributions=(
        Contribution(
            "network_inventory.device_address",
            Partner("ipam", DeviceAddresses()),
            lets_see=LetsSee(
                ("ipam.ip_range.name",), "To choose the range of a device's address."
            ),
        ),
    ),
    code="ipam",
    version="0.2.0a1",
    core=False,
    short_code="ipam",
    migration_prefix="ip",
    migration_branch="ipam",
    tables=TENANT_TABLES,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
    ),
    outbox_event_types=tuple(sorted(OUTBOX_EVENT_TYPES.values())),
    jobs=(
        JobSpec(
            code="ip_address_differences",
            handler="dotmac_ipam.differences:look_job",
            plane=ModulePlane.TENANT,
            interval_seconds=86400,
            description="List what is wrong in the address records.",
        ),
    ),
)

__all__ = ["module"]
