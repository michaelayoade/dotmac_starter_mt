"""An installation line says which plan line it installs.

Additive.

Revision ID: sa_0007_installation_line
Revises: sa_0007_line_end_day
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0007_installation_line"
down_revision = "sa_0007_line_end_day"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLES = ("quote_lines", "sales_order_lines")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table, sa.Column("for_line", sa.Integer(), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "for_line", schema=_SCHEMA)
