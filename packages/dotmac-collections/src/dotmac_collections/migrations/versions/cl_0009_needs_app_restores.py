"""Require the kernel's table of restores, which the chasing runs ask.

No schema change: this revision orders the lineage after the effect and proves
it against the live database.

Revision ID: cl_0009_needs_app_restores
Revises: cl_0008_stop_promises
Create Date: 2026-12-28
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "cl_0009_needs_app_restores"
down_revision = "cl_0008_stop_promises"
branch_labels = None

MODULE_CODE = "collections"
COMMON_REQUIRES = ("app_restores.v1",)

depends_on = resolve_depends_on(COMMON_REQUIRES, module=MODULE_CODE)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)


def downgrade() -> None:
    """Nothing was created."""
