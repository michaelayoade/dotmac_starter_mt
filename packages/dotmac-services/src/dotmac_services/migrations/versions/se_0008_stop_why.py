"""Why a service that is on stands on "To stop by hand".

Revision ID: se_0008_stop_why
Revises: se_0007_checked_off
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0008_stop_why"
down_revision = "se_0007_checked_off"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"
_TABLE = "service_instances"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("stop_why", sa.String(120)), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "stop_why", schema=_SCHEMA)
