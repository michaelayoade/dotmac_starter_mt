"""Require the platform audit trail a purge of a taken-over file is written to.

No schema change: this revision orders the lineage after the audit effect and
proves it against the live database. Each audit effect has its own revision
because Alembic cannot apply one revision ordered on two effects where one
supplier revision precedes the other.

Revision ID: fi_0006_platform_audit
Revises: fi_0005_uses_holds_takeover
Create Date: 2026-12-22
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fi_0006_platform_audit"
down_revision = "fi_0005_uses_holds_takeover"
branch_labels = None

MODULE_CODE = "files"
PLATFORM_REQUIRES = ("platform_audit_log.v1",)

depends_on = resolve_depends_on((), module=MODULE_CODE, platform=PLATFORM_REQUIRES)


def upgrade() -> None:
    if ModulePlane.PLATFORM in selected_module_planes(MODULE_CODE):
        require_prerequisites(op.get_bind(), PLATFORM_REQUIRES)


def downgrade() -> None:
    """Nothing was created."""
