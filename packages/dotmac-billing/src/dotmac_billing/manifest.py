"""Installable declaration for the dual-plane operational-receivables owner."""

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_billing.models import PLATFORM_TABLES, TENANT_TABLES

module = ModuleManifest(
    code="billing",
    version="0.1.0a17+dev",
    core=False,
    short_code="billing",
    migration_prefix="bi",
    migration_branch="billing",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    outbox_event_types=(
        "billing.posting.consequence.v1",
        "billing.withholding.released.v1",
        "billing.settlement.earmarked.v1",
        "billing.settlement.earmark.changed.v1",
        "billing.accounting.fact.v7",
        "billing.accounting.fact.v6",
        "billing.accounting.fact.v5",
        "billing.receivable.exposure.v2",
        "billing.accounting.fact.v4",
        "billing.accounting.fact.v1",
        "billing.accounting.fact.v2",
        "billing.accounting.fact.v3",
        "billing.receivable.position.v2",
        "billing.document.artifact.recorded.v1",
        "billing.document.artifact.repaired.v1",
        "billing.invoice.document.fact.v1",
        "billing.invoice.document.fact.v2",
        "billing.invoice.document.fact.v3",
        "billing.obligation.accepted.v1",
        "billing.receivable.exposure.v1",
        "billing.receivable.position.v1",
        "billing.settlement.accepted.v1",
    ),
    permissions=(
        PermissionSpec(
            code="billing.withholding.freeze",
            description=(
                "Freeze expected withholding on an already issued invoice that has "
                "no frozen component. Append-only and Tax-confirmed; the actor, "
                "command id and reason are recorded on every row."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="billing.opening_late_item.record",
            description=(
                "Record, apply or reverse a post-seal opening late item: a source "
                "open invoice the opening did not carry, or a source credit note "
                "applied to one open invoice. Books no revenue and no tax. "
                "Append-only; the actor, command id and evidence are recorded on "
                "every row."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="billing.withholding.release",
            description=(
                "Tax correction: release expected withholding the customer did "
                "not deduct. Raises the cash the invoice requires; reduces no "
                "debt. Append-only; the actor, command id and reason are "
                "recorded on every row."
            ),
            default_roles=("admin",),
        ),
    ),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name,),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
)

__all__ = ["module"]
