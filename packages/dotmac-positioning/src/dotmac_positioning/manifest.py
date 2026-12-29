"""Installable tenant-plane declaration for dotmac-positioning."""

from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.retiring import retiring

from dotmac_positioning import record_kinds as _record_kinds
from dotmac_positioning.models import TENANT_TABLES, TrackedUnit

module = module_manifest(
    resource(TrackedUnit, changes=False, actions=retiring(TrackedUnit, "is_active")),
    code="positioning",
    permissions=_record_kinds.RIGHTS,
    version="0.2.0a2",
    core=False,
    short_code="pos",
    migration_prefix="po",
    migration_branch="positioning",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

__all__ = ["module"]
