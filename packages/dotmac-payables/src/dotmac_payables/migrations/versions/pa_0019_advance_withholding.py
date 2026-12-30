"""Tax kept back on an advance to a supplier, and its share of a refund.

Revision ID: pa_0019_advance_withholding
Revises: pa_0018_supplier_flow
Create Date: 2026-12-27

At joining: build/supplier-flow holds pa_0018; whoever joins second puts its
step behind the other's.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0019_advance_withholding"
down_revision = "pa_0018_supplier_flow"
branch_labels = None
depends_on = None

_S = "mod_payables"
_FIGURE = sa.Numeric(20, 6)


def upgrade() -> None:
    for table, column in (
        ("supplier_advances", sa.Column("before_tax", _FIGURE, nullable=True)),
        ("supplier_advances", sa.Column("withheld", _FIGURE, nullable=True)),
        (
            "supplier_advances",
            sa.Column("withheld_account", sa.String(36), nullable=True),
        ),
        ("supplier_advances", sa.Column("refunded_tax", _FIGURE, nullable=True)),
        ("supplier_refunds", sa.Column("withheld", _FIGURE, nullable=True)),
    ):
        op.add_column(table, column, schema=_S)


def downgrade() -> None:
    op.drop_column("supplier_refunds", "withheld", schema=_S)
    for column in ("refunded_tax", "withheld_account", "withheld", "before_tax"):
        op.drop_column("supplier_advances", column, schema=_S)
