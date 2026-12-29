"""Verify the tenant settings the ticket screens read. No DDL.

Words and column choices are read through `settings_resolver`. A module that
owns tables proves what it needs in a revision.

Revision ID: tk_0017_tenant_settings
Revises: tk_0016_record_removal
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tk_0017_tenant_settings"
down_revision = "tk_0016_record_removal"
branch_labels = None

MODULE_CODE = "ticketing"
TENANT_REQUIRES = ("tenant_settings.v1",)
REQUIRES = TENANT_REQUIRES

depends_on = resolve_depends_on(
    TENANT_REQUIRES if ModulePlane.TENANT in selected_module_planes(MODULE_CODE) else ()
)


def upgrade() -> None:
    """Prove the effect, changing no object or row."""
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)


def downgrade() -> None:
    """Nothing to undo: ``upgrade`` only verified the provider catalogue."""
