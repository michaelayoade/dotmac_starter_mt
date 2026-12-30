"""Order lines, deliveries and orders are picked, not typed; a bill names its source.

Revision ID: pa_0012_picked_sources
Revises: pa_0011_asset_lines
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0012_picked_sources"
down_revision = "pa_0011_asset_lines"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"
#: Held an id as text before.
_PICKED = (
    ("supplier_bill_lines", "order_line"),
    ("supplier_bill_lines", "receipt"),
    ("supplier_advances", "purchase_order"),
)
_NAMED = ("purchase_order_id", "goods_receipt_id")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, column in _PICKED:
        # a value that is no id stops the upgrade; nothing is dropped
        op.alter_column(
            table,
            column,
            type_=sa.Uuid(),
            postgresql_using=f"NULLIF(btrim({column}), '')::uuid",
            schema=_S,
        )
    for column in _NAMED:
        op.add_column(
            "supplier_bills", sa.Column(column, sa.Uuid(), nullable=True), schema=_S
        )

    op.add_column(
        "supplier_bill_lines",
        sa.Column("asset_pieces", sa.String(4000), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("supplier_bill_lines", "asset_pieces", schema=_S)
    for column in _NAMED:
        op.drop_column("supplier_bills", column, schema=_S)
    for table, column in _PICKED:
        op.alter_column(table, column, type_=sa.String(36), schema=_S)
