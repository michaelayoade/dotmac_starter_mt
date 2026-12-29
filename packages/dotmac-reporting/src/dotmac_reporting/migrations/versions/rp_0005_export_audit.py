"""Require the audit trail every export is written to.

No schema change. Separate from ``rp_0004``: Alembic cannot apply one revision
ordered on both the settings and the audit effects.

Revision ID: rp_0005_export_audit
Revises: rp_0004_exports
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "rp_0005_export_audit"
down_revision = "rp_0004_exports"
branch_labels = None
REQUIRES = ("tenant_audit_log.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing was created."""
