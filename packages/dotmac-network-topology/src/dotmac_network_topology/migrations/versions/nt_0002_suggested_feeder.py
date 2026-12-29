"""Which end of a link the devices say feeds the other.

Revision ID: nt_0002_suggested_feeder
Revises: nt_0001_network_topology
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nt_0002_suggested_feeder"
down_revision = "nt_0001_network_topology"
branch_labels = None
depends_on = None
_SCHEMA = "mod_nettop"


def upgrade() -> None:
    op.add_column(
        "links", sa.Column("suggested_feeder", sa.String(200)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("links", "suggested_feeder", schema=_SCHEMA)
