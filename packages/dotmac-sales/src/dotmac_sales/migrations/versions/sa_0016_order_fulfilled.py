"""When an order was first delivered in full.

Revision ID: sa_0016_order_fulfilled
Revises: sa_0015_order_held
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0016_order_fulfilled"
down_revision = "sa_0015_order_held"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column("fulfilled_at", sa.DateTime(timezone=True), nullable=True),
        schema="mod_sales",
    )
    op.execute("GRANT UPDATE (fulfilled_at) ON mod_sales.sales_orders TO app_user;")


def downgrade() -> None:
    op.drop_column("sales_orders", "fulfilled_at", schema="mod_sales")
