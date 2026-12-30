"""A check of a customer device keeps what it aimed at and what it found.

Two nullable columns beside restarts; going back drops what was found.

Revision ID: nc_0006_device_checks
Revises: nc_0005_sign_in_sending
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0006_device_checks"
down_revision = "nc_0005_sign_in_sending"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "device_restarts", sa.Column("target", sa.String(253)), schema=_SCHEMA
    )
    op.add_column(
        "device_restarts", sa.Column("answer", sa.String(4000)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("device_restarts", "answer", schema=_SCHEMA)
    op.drop_column("device_restarts", "target", schema=_SCHEMA)
