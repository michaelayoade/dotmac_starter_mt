"""An order keeps the billing account it was paid or agreed on (D-623).

Revision ID: sa_0033_order_account
Revises: sa_0031_portal_enquiry
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0033_order_account"
down_revision = "sa_0031_portal_enquiry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column("billing_account_id", sa.Uuid(), nullable=True),
        schema="mod_sales",
    )
    op.execute("GRANT UPDATE (billing_account_id) ON mod_sales.sales_orders TO app_user")


def downgrade() -> None:
    op.drop_column("sales_orders", "billing_account_id", schema="mod_sales")
