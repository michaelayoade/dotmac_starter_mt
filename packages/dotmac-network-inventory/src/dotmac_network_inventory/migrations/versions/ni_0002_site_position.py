"""A site's point on the map.

Revision ID: ni_0002_site_position
Revises: ni_0001_network_inventory
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ni_0002_site_position"
down_revision = "ni_0001_network_inventory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sites", sa.Column("position", sa.String(40)), schema="mod_netinv"
    )


def downgrade() -> None:
    op.drop_column("sites", "position", schema="mod_netinv")
