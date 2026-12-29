"""How a conversation ended, in the team's own words.

ADDS ONLY: one empty column on `conversations`.

Revision ID: ib_0009_outcome
Revises: ib_0008_conversation_moves
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ib_0009_outcome"
down_revision = "ib_0008_conversation_moves"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("outcome", sa.String(120), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "conversations",
        sa.Column("labelled_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("conversations", "labelled_at", schema=_SCHEMA)
    op.drop_column("conversations", "outcome", schema=_SCHEMA)
