"""Who checked a service off, and the long-ended ones to stop.

Revision ID: se_0007_checked_off
Revises: se_0006_stop_by_hand
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0007_checked_off"
down_revision = "se_0006_stop_by_hand"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"
_TABLE = "service_instances"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("stop_old", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("stopped_by_hand_by", sa.String(160)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "stopped_by_hand_by", schema=_SCHEMA)
    op.drop_column(_TABLE, "stop_old", schema=_SCHEMA)
