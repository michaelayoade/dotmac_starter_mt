"""A purchase request may name the low stock level it was asked for.

Revision ID: pc_0008_low_stock
Revises: pc_0007_receipt_rate
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0008_low_stock"
down_revision = "pc_0007_receipt_rate"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_T = "purchase_requisitions"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(_T, sa.Column("stock_level_id", sa.Uuid(), nullable=True), schema=_S)
    name = sa.Column("stock_level_name", sa.String(200), nullable=True)
    op.add_column(_T, name, schema=_S)


def downgrade() -> None:
    op.drop_column(_T, "stock_level_name", schema=_S)
    op.drop_column(_T, "stock_level_id", schema=_S)
