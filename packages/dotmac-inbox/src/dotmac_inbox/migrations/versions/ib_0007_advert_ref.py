"""The advert a conversation started from, as the provider names it, and the
connection it runs on.

ADDS ONLY: two empty columns on `conversations`.

Revision ID: ib_0007_advert_ref
Revises: ib_0006_web_chat
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ib_0007_advert_ref"
down_revision = "ib_0006_web_chat"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("advert_ref", sa.String(240), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "conversations",
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("conversations", "connection_id", schema=_SCHEMA)
    op.drop_column("conversations", "advert_ref", schema=_SCHEMA)
