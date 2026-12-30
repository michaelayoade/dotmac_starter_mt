"""What an order had to be paid when its payment confirmed it.

Revision ID: sa_0020_asked_amount
Revises: sa_0019_open_quote
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0020_asked_amount"
down_revision = "sa_0019_open_quote"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column("asked_amount", sa.Numeric(20, 6), nullable=True),
        schema="mod_sales",
    )
    op.execute("GRANT UPDATE (asked_amount) ON mod_sales.sales_orders TO app_user;")


def downgrade() -> None:
    op.drop_column("sales_orders", "asked_amount", schema="mod_sales")
