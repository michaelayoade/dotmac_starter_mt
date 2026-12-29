"""Closing access from outside has its own place beside the ordinary change.

Revision ID: nc_0012_closing_place
Revises: nc_0011_shut_again
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0012_closing_place"
down_revision = "nc_0011_shut_again"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"
_TABLE = "device_changes"
_INDEX = "uq_netctrl_one_open_change"
_OPEN = "state IN ('approval', 'approved', 'waiting', 'unknown')"


def _index(*columns: str) -> None:
    op.create_index(
        _INDEX,
        _TABLE,
        list(columns),
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_OPEN),
    )


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("closes", sa.Boolean(), nullable=False, server_default="false"),
        schema=_SCHEMA,
    )
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    _index("tenant_id", "access_id", "closes")


def downgrade() -> None:
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    _index("tenant_id", "access_id")
    op.drop_column(_TABLE, "closes", schema=_SCHEMA)
