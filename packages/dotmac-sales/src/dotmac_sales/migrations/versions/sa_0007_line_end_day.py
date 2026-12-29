"""The day a line's running service was ended with its order.

Revision ID: sa_0007_line_end_day
Revises: sa_0006_discount_periods
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0007_line_end_day"
down_revision = "sa_0006_discount_periods"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "sales_order_lines",
        sa.Column("end_service_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("sales_order_lines", "end_service_on", schema=_SCHEMA)
