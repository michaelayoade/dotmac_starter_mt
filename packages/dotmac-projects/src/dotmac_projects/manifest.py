"""Installable manifest for the tenant-only projects owner."""

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_projects.contracts import COMMENT_ERASE_PERMISSION
from dotmac_projects.models import TENANT_TABLES

module = ModuleManifest(
    code="projects",
    version="0.1.0a2",
    core=False,
    short_code="projects",
    migration_prefix="pj",
    migration_branch="projects",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    permissions=(
        PermissionSpec(
            code=COMMENT_ERASE_PERMISSION,
            description=(
                "Erase the text of a withdrawn project or task comment. The line, "
                "author, date and withdrawing actor stay; the text cannot be "
                "recovered from this module. Checked inside the command."
            ),
            default_roles=("admin",),
        ),
    ),
)

__all__ = ["module"]
