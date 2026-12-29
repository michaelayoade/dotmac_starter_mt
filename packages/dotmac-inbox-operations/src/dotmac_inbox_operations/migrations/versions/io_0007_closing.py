"""What a team asks before one of its conversations is closed. Off: nothing.

ADDS ONLY: three columns on `inbox_queues`.

Revision ID: io_0007_closing
Revises: io_0006_queue_members
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "io_0007_closing"
down_revision = "io_0006_queue_members"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox_ops"
_TABLE = "inbox_queues"


def _flag(name: str) -> sa.Column:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false())


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("closing_outcomes", sa.String(500), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(_TABLE, _flag("closing_tag"), schema=_SCHEMA)
    op.add_column(_TABLE, _flag("closing_record"), schema=_SCHEMA)


def downgrade() -> None:
    for name in ("closing_record", "closing_tag", "closing_outcomes"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
