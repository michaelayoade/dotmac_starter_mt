"""What shuts access from outside again is kept with the wish that opened it.

Revision ID: nc_0011_shut_again
Revises: nc_0010_device_presets
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0011_shut_again"
down_revision = "nc_0010_device_presets"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "device_sections", sa.Column("shut", sa.Text(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("device_sections", "shut", schema=_SCHEMA)
