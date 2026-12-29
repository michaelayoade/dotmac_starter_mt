"""A delivery in another currency keeps its exchange rate.

Revision ID: pc_0007_receipt_rate
Revises: pc_0006_quote_goods
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pc_0007_receipt_rate"
down_revision = "pc_0006_quote_goods"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_procurement"
_T = "goods_receipts"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(_T, sa.Column("rate", sa.Numeric(20, 6), nullable=True), schema=_S)
    op.add_column(
        _T, sa.Column("rate_reason", sa.String(240), nullable=True), schema=_S
    )


def downgrade() -> None:
    op.drop_column(_T, "rate_reason", schema=_S)
    op.drop_column(_T, "rate", schema=_S)
