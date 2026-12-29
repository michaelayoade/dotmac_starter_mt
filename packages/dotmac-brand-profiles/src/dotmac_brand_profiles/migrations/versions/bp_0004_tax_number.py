"""The company's tax number beside its legal name.

Revision ID: bp_0004_tax_number
Revises: bp_0003_brand_versions
Create Date: 2026-12-26

One nullable column on each of the three tables that carry brand values.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bp_0004_tax_number"
down_revision = "bp_0003_brand_versions"
branch_labels = None
depends_on = None

_TABLES = ("brand_profiles", "brand_profile_versions", "platform_brand_profiles")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("tax_number", sa.String(80)), schema="mod_brand")


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "tax_number", schema="mod_brand")
