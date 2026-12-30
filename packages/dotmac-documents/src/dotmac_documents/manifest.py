"""Tenant-only module declaration for controlled documents."""

from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_documents import record_kinds as _record_kinds
from dotmac_documents.models import TABLES

module = module_manifest(
    # no list: nothing in an app makes a library (D-1103), and who sees a
    # document is decided record by record
    code="documents",
    permissions=_record_kinds.RIGHTS,
    version="0.1.0a1",
    core=False,
    short_code="documents",
    migration_prefix="do",
    migration_branch="documents",
    tables=TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

__all__ = ["module"]
