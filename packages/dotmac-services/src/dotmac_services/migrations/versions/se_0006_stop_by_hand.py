"""The list of services to stop by hand while the network isn't told.

Revision ID: se_0006_stop_by_hand
Revises: se_0005_put_back
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0006_stop_by_hand"
down_revision = "se_0005_put_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"
_TABLE = "service_instances"
_INDEX = "ix_service_instances_stop_due"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("stop_due", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("stopped_by_hand_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.create_index(_INDEX, _TABLE, ["tenant_id", "stop_due"], schema=_SCHEMA)


def downgrade() -> None:
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "stopped_by_hand_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "stop_due", schema=_SCHEMA)
