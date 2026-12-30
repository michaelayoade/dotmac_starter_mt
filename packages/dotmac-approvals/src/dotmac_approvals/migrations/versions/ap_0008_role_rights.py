"""The module asks who holds a right: the kernel's table must be there (tenant
plane). Nothing is changed; the step refuses a database that lacks it.

Revision ID: ap_0008_role_rights
Revises: ap_0007_authority_limits
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ap_0008_role_rights"
down_revision = "ap_0007_authority_limits"
branch_labels = None

MODULE_CODE = "approvals"
TENANT_REQUIRES = ("role_rights.v1",)
depends_on = resolve_depends_on(
    (), module=MODULE_CODE, tenant=TENANT_REQUIRES, platform=()
)


def upgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes(MODULE_CODE):
        require_prerequisites(op.get_bind(), TENANT_REQUIRES)


def downgrade() -> None:
    pass
