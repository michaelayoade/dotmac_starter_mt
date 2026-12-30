"""Installable manifest for the tenant-only Surveys owner."""

from dotmac_forms import QUESTIONNAIRES_V1
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_surveys import record_kinds as _record_kinds  # noqa: F401
from dotmac_surveys.models import TENANT_TABLES

module = ModuleManifest(
    code="surveys",
    links=(
        LinkRef("dotmac_surveys.customer_had_link:module", ("surveys", "customers")),
    ),
    version="0.2.0a2",
    core=False,
    short_code="surveys",
    migration_prefix="sv",
    migration_branch="surveys",
    tables=TENANT_TABLES,
    # a questionnaire is one of Forms'
    dependencies=("forms",),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        RECORD_REMOVAL_V1.name,
        APP_KEY_GUARD_V1.name,
        QUESTIONNAIRES_V1.name,
    ),
)

__all__ = ["module"]
