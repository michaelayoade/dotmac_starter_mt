"""An order keeps that its VAT waits for a person, so no list asks tax per row.

Revision ID: sa_0025_tax_waits
Revises: sa_0023_order_tax_agreed
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0025_tax_waits"
down_revision = "sa_0023_order_tax_agreed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column("tax_waits", sa.String(20), nullable=True),
        schema="mod_sales",
    )
    op.execute("GRANT UPDATE (tax_waits) ON mod_sales.sales_orders TO app_user;")


def downgrade() -> None:
    op.drop_column("sales_orders", "tax_waits", schema="mod_sales")
