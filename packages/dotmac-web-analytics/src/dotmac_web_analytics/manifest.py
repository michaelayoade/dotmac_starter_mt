"""Tenant-only module declaration for first-party web analytics."""

from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.retiring import retiring

from dotmac_web_analytics import details as _details  # noqa: F401
from dotmac_web_analytics import record_kinds as _record_kinds
from dotmac_web_analytics.models import TENANT_TABLES, AnalyticsProperty

module = module_manifest(
    resource(AnalyticsProperty, changes=False, actions=retiring(AnalyticsProperty)),
    code="web_analytics",
    permissions=_record_kinds.RIGHTS,
    version="0.2.0a1",
    core=False,
    short_code="webanalytics",
    migration_prefix="wa",
    migration_branch="web_analytics",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

__all__ = ["module"]
