"""Manifest for response obligations.

The `outbox_event_types` are the point of the module's outward edge. A breach
that only writes a row is a report nobody reads at the moment it matters; these
two events commit with the observation, and Messaging/Integrator delivers.

Commands declare no `permissions`; the one right is to read the figures.
Starting, pausing and completing a clock are consequences of decisions other
owners already authorized — a ticket was answered, a conversation was assigned,
an agent went offline. Adding a permission to them would put a second authorization check in front of a decision
that has already been made, which is how a legitimate state change ends up
silently not recorded.
"""

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_response_obligations import details as _details  # noqa: F401
from dotmac_response_obligations import record_kinds as _record_kinds
from dotmac_response_obligations.figures import DATASETS, MEASURES, READ
from dotmac_response_obligations.models import TENANT_TABLES

module = ModuleManifest(
    code="response_obligations",
    version="0.1.0a2",
    core=False,
    short_code="sla",
    migration_prefix="ro",
    migration_branch="response_obligations",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        RECORD_REMOVAL_V1.name,
    ),
    outbox_event_types=(
        "response_obligations.obligation_at_risk.v1",
        "response_obligations.obligation_breached.v1",
    ),
    # how often a promise was kept, where reporting is loaded
    works_with=("reporting",),
    datasets=DATASETS,
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(
            READ, "See how often deadlines were met", default_roles=("admin",)
        ),
    ),
    contributions=tuple(Contribution(MEASURES_POINT, item) for item in MEASURES),
)

__all__ = ["module"]
