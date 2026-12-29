"""A login being moved: the sign-in server that still has to refuse it.

Revision ID: nc_0015_moved_from
Revises: nc_0014_sign_ins
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0015_moved_from"
down_revision = "nc_0014_sign_ins"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "device_access", sa.Column("moved_from", sa.String(160)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("device_access", "moved_from", schema=_SCHEMA)
