"""The set-up connection a mailing is sent by.

Revision ID: ca_0009_connection
Revises: ca_0008_marketing
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ca_0009_connection"
down_revision = "ca_0008_marketing"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("connection_id", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("campaigns", "connection_id", schema=_SCHEMA)
