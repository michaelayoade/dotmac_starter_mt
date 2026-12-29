"""Receipt and return lines keep which assets their pieces are.

Revision ID: pc_0005_asset_pieces
Revises: pc_0004_named_sources
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0005_asset_pieces"
down_revision = "pc_0004_named_sources"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_TABLES = ("goods_receipt_lines", "supplier_return_lines")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table in _TABLES:
        op.add_column(
            table, sa.Column("asset_pieces", sa.Text(), nullable=True), schema=_S
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "asset_pieces", schema=_S)
