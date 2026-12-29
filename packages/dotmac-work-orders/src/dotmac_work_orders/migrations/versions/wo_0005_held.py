"""Why a visit is held: its order waits for money.

Revision ID: wo_0005_held
Revises: wo_0004_signoff
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0005_held"
down_revision = "wo_0004_signoff"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"


def upgrade() -> None:
    op.add_column(
        "work_orders",
        sa.Column("held_why", sa.String(120), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("work_orders", "held_why", schema=_SCHEMA)
