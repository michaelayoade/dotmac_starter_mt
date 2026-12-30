"""A claim or advance in another currency keeps the rate it was booked at.

Revision ID: ex_0011_kept_rates
Revises: ex_0010_rule_names_a_role
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0011_kept_rates"
down_revision = "ex_0010_rule_names_a_role"
branch_labels = None
depends_on = None

_TABLES = ("expense_claims", "expense_cash_advances")
_SCHEMA = "mod_expenses"


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table, sa.Column("rate", sa.Numeric(18, 6), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "rate", schema=_SCHEMA)
