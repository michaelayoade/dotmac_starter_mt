"""How long an agreed discount holds, on the quote.

Revision ID: sa_0006_discount_periods
Revises: sa_0005_line_cancel
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0006_discount_periods"
down_revision = "sa_0005_line_cancel"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column(
        "quotes",
        sa.Column("discount_periods", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_sales_quotes_discount_periods",
        "quotes",
        "discount_periods >= 1",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_sales_quotes_discount_periods", "quotes", type_="check", schema=_SCHEMA
    )
    op.drop_column("quotes", "discount_periods", schema=_SCHEMA)
