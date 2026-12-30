"""The time of a visit that was first agreed.

Earlier visits keep it empty: nothing is guessed.

Revision ID: wo_0006_first_agreed
Revises: wo_0005_held
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0006_first_agreed"
down_revision = "wo_0005_held"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"


def upgrade() -> None:
    op.add_column(
        "work_orders",
        sa.Column("first_agreed_start", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("work_orders", "first_agreed_start", schema=_SCHEMA)
