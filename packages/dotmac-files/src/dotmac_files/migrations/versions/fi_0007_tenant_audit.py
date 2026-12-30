"""Require the tenant audit trail a purge of a taken-over file is written to.

No schema change: this revision orders the lineage after the audit effect and
proves it against the live database. Each audit effect has its own revision
because Alembic cannot apply one revision ordered on two effects where one
supplier revision precedes the other.

Revision ID: fi_0007_tenant_audit
Revises: fi_0006_platform_audit
Create Date: 2026-12-22
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fi_0007_tenant_audit"
down_revision = "fi_0006_platform_audit"
branch_labels = None

MODULE_CODE = "files"
TENANT_REQUIRES = ("tenant_audit_log.v1",)

depends_on = resolve_depends_on((), module=MODULE_CODE, tenant=TENANT_REQUIRES)


def upgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)


def downgrade() -> None:
    """Nothing was created."""
