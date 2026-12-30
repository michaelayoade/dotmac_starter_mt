"""Verify the settings tables the posting engine reads and writes.

The posting settings live in the kernel's settings tables, so
`tenant_settings.v1` is verified here. No table of this module changes.

Revision ID: ac_0006_tenant_settings
Revises: ac_0005_posting_intake
Create Date: 2026-12-23
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ac_0006_tenant_settings"
down_revision = "ac_0005_posting_intake"
branch_labels = None

REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing was changed."""
