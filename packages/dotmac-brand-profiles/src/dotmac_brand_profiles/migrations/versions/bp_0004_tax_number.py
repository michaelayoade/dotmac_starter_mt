"""The company's tax number beside its legal name.

Revision ID: bp_0004_tax_number
Revises: bp_0003_brand_versions
Create Date: 2026-12-26

One nullable column on each table of the installation that carries brand values.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bp_0004_tax_number"
down_revision = "bp_0003_brand_versions"
branch_labels = None
depends_on = None


def _tables() -> tuple[str, ...]:
    """Those of the planes this installation has; the others were never made."""
    planes = selected_module_planes("brand_profiles")
    tables: tuple[str, ...] = ()
    if ModulePlane.TENANT in planes:
        tables += ("brand_profiles", "brand_profile_versions")
    if ModulePlane.PLATFORM in planes:
        tables += ("platform_brand_profiles",)
    return tables


def upgrade() -> None:
    for table in _tables():
        op.add_column(table, sa.Column("tax_number", sa.String(80)), schema="mod_brand")


def downgrade() -> None:
    for table in _tables():
        op.drop_column(table, "tax_number", schema="mod_brand")
