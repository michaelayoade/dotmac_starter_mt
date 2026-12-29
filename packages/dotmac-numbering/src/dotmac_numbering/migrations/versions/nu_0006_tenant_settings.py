"""Require the settings tables the numbering page reads the display time zone from.

No schema change: this revision orders the lineage after the effect and proves
it against the live database. One effect per revision, because Alembic cannot
apply one revision ordered on two effects where one supplier revision precedes
the other.

Revision ID: nu_0006_tenant_settings
Revises: nu_0005_tenant_audit
Create Date: 2026-12-23
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nu_0006_tenant_settings"
down_revision = "nu_0005_tenant_audit"
branch_labels = None

MODULE_CODE = "numbering"
TENANT_REQUIRES = ("tenant_settings.v1",)

depends_on = resolve_depends_on((), module=MODULE_CODE, tenant=TENANT_REQUIRES)


def upgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)


def downgrade() -> None:
    """Nothing was created."""
