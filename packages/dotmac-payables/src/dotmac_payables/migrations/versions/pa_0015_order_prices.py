"""A bill handed in keeps the order's prices it was handed in against.

Revision ID: pa_0015_order_prices
Revises: pa_0014_rate_reason
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0015_order_prices"
down_revision = "pa_0014_rate_reason"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
_T = "supplier_bills"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        _T, sa.Column("order_prices", sa.Text(), nullable=True), schema=_S
    )


def downgrade() -> None:
    op.drop_column(_T, "order_prices", schema=_S)
