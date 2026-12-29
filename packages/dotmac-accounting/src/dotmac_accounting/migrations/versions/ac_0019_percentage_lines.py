"""A statement layout line may show one line as a percentage of another.

Revision ID: ac_0019_percentage_lines
Revises: ac_0018_month_signatures
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0019_percentage_lines"
down_revision = "ac_0018_month_signatures"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TABLE = "statement_layout_lines"


def upgrade() -> None:
    for name in ("ratio_of", "ratio_over"):
        op.add_column(
            _TABLE, sa.Column(name, sa.Integer(), nullable=True), schema=_SCHEMA
        )
    op.create_check_constraint(
        "ck_statement_layout_lines_ratio",
        _TABLE,
        "(ratio_of IS NULL AND ratio_over IS NULL) OR (ratio_of IS NOT NULL "
        "AND ratio_over IS NOT NULL AND from_code = '' AND to_code = '')",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("ratio_over", "ratio_of"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
