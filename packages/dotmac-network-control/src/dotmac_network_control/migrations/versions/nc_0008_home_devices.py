"""Who is in a customer's home is kept apart from the other answers.

One nullable column beside device requests; going back drops it.

Revision ID: nc_0008_home_devices
Revises: nc_0007_olt_writing
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0008_home_devices"
down_revision = "nc_0007_olt_writing"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "device_restarts", sa.Column("homes", sa.String(4000)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("device_restarts", "homes", schema=_SCHEMA)
