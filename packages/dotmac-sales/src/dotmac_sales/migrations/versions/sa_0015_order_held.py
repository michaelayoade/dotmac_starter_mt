"""An order held for money taken back: which taking back was looked at, whether
its lines are still to be told, and whether a person waived the payment.

Revision ID: sa_0015_order_held
Revises: sa_0014_order_waits
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0015_order_held"
down_revision = "sa_0014_order_waits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sales_orders",
        sa.Column("held_by", sa.Uuid(), nullable=True),
        schema="mod_sales",
    )
    for name in ("lines_pending", "unpaid_by_choice"):
        op.add_column(
            "sales_orders",
            sa.Column(name, sa.Boolean(), nullable=True),
            schema="mod_sales",
        )
    op.execute(
        "GRANT UPDATE (held_by, lines_pending, unpaid_by_choice) "
        "ON mod_sales.sales_orders TO app_user;"
    )


def downgrade() -> None:
    for name in ("unpaid_by_choice", "lines_pending", "held_by"):
        op.drop_column("sales_orders", name, schema="mod_sales")
