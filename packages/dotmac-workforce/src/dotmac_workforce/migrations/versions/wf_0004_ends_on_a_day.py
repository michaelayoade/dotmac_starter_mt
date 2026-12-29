"""Skills, held skills and shifts end on a day and stay as history.

Revision ID: wf_0004_ends_on_a_day
Revises: wf_0003_availability_ends
Create Date: 2026-12-26

Adds one empty-able column to each table.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wf_0004_ends_on_a_day"
down_revision = "wf_0003_availability_ends"
branch_labels = None
depends_on = None
_SCHEMA = "mod_workforce"
_TABLES = ("workforce_skills", "worker_skills", "workforce_shifts")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table, sa.Column("ended_on", sa.Date(), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_column(table, "ended_on", schema=_SCHEMA)
