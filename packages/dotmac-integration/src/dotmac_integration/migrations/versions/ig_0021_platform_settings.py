"""Verify the settings tables the holding time of a held call is read from.

The setting lives in the kernel's settings tables, so ``tenant_settings.v1`` is
verified here. No table of this module changes.

Revision ID: ig_0021_platform_settings
Revises: ig_0020_sealed_inputs
Create Date: 2026-12-23
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ig_0021_platform_settings"
down_revision = "ig_0020_sealed_inputs"
branch_labels = None

COMMON_REQUIRES = ("tenant_settings.v1",)
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES
depends_on = resolve_depends_on(COMMON_REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)


def downgrade() -> None:
    """Nothing was changed."""
