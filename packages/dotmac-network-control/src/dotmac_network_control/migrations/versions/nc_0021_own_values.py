"""A customer's own Wi-Fi and home network.

Revision ID: nc_0021_own_values
Revises: nc_0020_custody_events
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0021_own_values"
down_revision = "nc_0020_custody_events"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column(
        "device_secrets", sa.Column("held_why", sa.String(16)), schema=_SCHEMA
    )
    op.add_column(
        "device_secrets", sa.Column("given_account", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "device_secrets",
        sa.Column("taken_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.add_column("device_access", sa.Column("own_day", sa.Date()), schema=_SCHEMA)
    op.add_column(
        "device_access",
        sa.Column("own_count", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )
    # D-1430: what a customer gave and no device took waits for a new press
    op.execute(
        "UPDATE mod_netctrl.device_secrets SET held_why = 'kept' "
        "WHERE customer_mark IS NOT NULL "
        "AND (sent IS NULL OR sent <> customer_mark)"
    )


def downgrade() -> None:
    for name in ("own_count", "own_day"):
        op.drop_column("device_access", name, schema=_SCHEMA)
    for name in ("taken_at", "given_account", "held_why"):
        op.drop_column("device_secrets", name, schema=_SCHEMA)
