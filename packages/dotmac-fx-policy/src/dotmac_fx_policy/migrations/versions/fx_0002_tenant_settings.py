"""Verify the settings tables the rate selection reads.

No table of this module changes.

Revision ID: fx_0002_tenant_settings
Revises: fx_0001_fx_policy
Create Date: 2026-12-26
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fx_0002_tenant_settings"
down_revision = "fx_0001_fx_policy"
branch_labels = None

REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing was changed."""
