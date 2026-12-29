"""An order remembers that sending its pay link failed, to be tried again.

Revision ID: sa_0021_pay_link_unsent
Revises: sa_0020_asked_amount
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0021_pay_link_unsent"
down_revision = "sa_0020_asked_amount"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column(
            "pay_link_unsent", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema="mod_sales",
    )
    op.execute("GRANT UPDATE (pay_link_unsent) ON mod_sales.sales_orders TO app_user;")


def downgrade() -> None:
    op.drop_column("sales_orders", "pay_link_unsent", schema="mod_sales")
