"""What is wrong with a watched device, in words: it has never answered.

Revision ID: no_0006_never_answered
Revises: no_0005_availability_periods
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "no_0006_never_answered"
down_revision = "no_0005_availability_periods"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netobs"


def upgrade() -> None:
    op.add_column(
        "watched_devices", sa.Column("trouble", sa.String(80)), schema=_SCHEMA
    )
    op.add_column(
        "watched_devices",
        sa.Column("never_since", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("watched_devices", "never_since", schema=_SCHEMA)
    op.drop_column("watched_devices", "trouble", schema=_SCHEMA)
