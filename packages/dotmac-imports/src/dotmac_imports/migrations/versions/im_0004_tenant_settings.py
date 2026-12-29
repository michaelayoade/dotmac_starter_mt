"""Verify the settings tables that reading an import's limits reads.

The limits are kernel settings, so `tenant_settings.v1` is verified here. No
table of this module changes.

Revision ID: im_0004_tenant_settings
Revises: im_0003_run_memory
Create Date: 2026-12-25
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "im_0004_tenant_settings"
down_revision = "im_0003_run_memory"
branch_labels = None

REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing was changed."""
