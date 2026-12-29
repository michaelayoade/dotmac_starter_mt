"""A hold under which a person reads only what is their own.

One column, false for every row there is.

Revision ID: 0074_hold_own_only
Revises: 0075_history_seals
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0074_hold_own_only"
down_revision = "0075_history_seals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "access_holds",
        sa.Column("own_only", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("access_holds", "own_only")
