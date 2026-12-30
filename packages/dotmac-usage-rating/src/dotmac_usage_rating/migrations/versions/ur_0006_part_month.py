"""What a person chose for a month in which charging moved here.

Revision ID: ur_0006_part_month
Revises: ur_0005_month_amount
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0006_part_month"
down_revision = "ur_0005_month_amount"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage_rate"
_TABLE = "usage_months"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("part_month_choice", sa.String(16)), schema=_SCHEMA)


def downgrade() -> None:
    chosen = op.get_bind().execute(
        sa.text(
            f"SELECT count(*) FROM {_SCHEMA}.{_TABLE} "  # noqa: S608
            "WHERE part_month_choice IS NOT NULL"
        )
    )
    if chosen.scalar_one():
        raise RuntimeError("usage_months keeps what a person chose; not dropped")
    op.drop_column(_TABLE, "part_month_choice", schema=_SCHEMA)
