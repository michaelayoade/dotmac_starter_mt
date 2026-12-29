"""A row of "what may be sent" keeps the connection it was made for.

A row kept before this has none and is found by its name until the
connection is chosen on it again.

Revision ID: nc_0022_sending_connection
Revises: nc_0021_own_values
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0022_sending_connection"
down_revision = "nc_0021_own_values"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "send_policies", sa.Column("connection_id", sa.Uuid()), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("send_policies", "connection_id", schema=_SCHEMA)
