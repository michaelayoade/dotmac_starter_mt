"""Installable declaration for the tenant accounting owner."""

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_accounting.models import TABLES
from dotmac_accounting.posting_jobs import POSTING_JOBS
from dotmac_accounting.posting_settings import DOMAIN as POSTING_DOMAIN

module = ModuleManifest(
    code="accounting",
    version="0.1.0a4",
    core=False,
    short_code="accounting",
    migration_prefix="ac",
    migration_branch="accounting",
    tables=TABLES,
    setting_domains=(str(POSTING_DOMAIN),),
    jobs=POSTING_JOBS,
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
    ),
)

__all__ = ["module"]
