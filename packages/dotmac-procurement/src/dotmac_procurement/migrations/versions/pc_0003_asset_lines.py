"""An order line may say its goods become assets.

Revision ID: pc_0003_asset_lines
Revises: pc_0002_goods_receipts
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0003_asset_lines"
down_revision = "pc_0002_goods_receipts"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_T = "purchase_order_lines"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        _T, sa.Column("asset_category_id", sa.Uuid(), nullable=True), schema=_S
    )
    op.add_column(
        _T,
        sa.Column("asset_category_name", sa.String(200), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    used = f"SELECT 1 FROM {_S}.{_T} WHERE asset_category_id IS NOT NULL"  # noqa: S608
    if op.get_bind().scalar(sa.text(f"SELECT EXISTS ({used})")):
        raise RuntimeError("order lines name asset categories; not dropped")
    op.drop_column(_T, "asset_category_name", schema=_S)
    op.drop_column(_T, "asset_category_id", schema=_S)
