"""A line left open at closing says which right shows it (D-901).

Revision ID: ac_0025_month_left_open_right
Revises: ac_0024_total_words
Create Date: 2026-12-27

Two new columns. Lines kept before have no right: they are shown to nobody and
counted on the month's page. No row is changed by this step.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0025_month_left_open_right"
down_revision = "ac_0024_total_words"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TABLE = "month_left_open"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("read_right", sa.String(120), nullable=False, server_default=""),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("stands_for", sa.Integer(), nullable=False, server_default="1"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "stands_for", schema=_SCHEMA)
    op.drop_column(_TABLE, "read_right", schema=_SCHEMA)
