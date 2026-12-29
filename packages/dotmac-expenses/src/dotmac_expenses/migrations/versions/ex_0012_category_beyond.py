"""A category says what happens over its limit or without its receipt.

Both start at refuse, which is what was done before.

Revision ID: ex_0012_category_beyond
Revises: ex_0011_kept_rates
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0012_category_beyond"
down_revision = "ex_0011_kept_rates"
branch_labels = None
depends_on = None

_TABLE = "expense_categories"
_SCHEMA = "mod_expenses"
_COLUMNS = ("over_limit", "missing_receipt")


def upgrade() -> None:
    for column in _COLUMNS:
        op.add_column(
            _TABLE,
            sa.Column(column, sa.String(8), nullable=False, server_default="refuse"),
            schema=_SCHEMA,
        )
    op.create_check_constraint(
        "ck_expense_categories_beyond",
        _TABLE,
        "over_limit IN ('refuse', 'warn') AND missing_receipt IN ('refuse', 'warn')",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_expense_categories_beyond", _TABLE, schema=_SCHEMA, type_="check"
    )
    for column in _COLUMNS:
        op.drop_column(_TABLE, column, schema=_SCHEMA)
