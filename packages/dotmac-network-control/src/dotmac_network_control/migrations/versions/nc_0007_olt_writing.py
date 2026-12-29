"""An OLT says whether what was written to it is saved.

Two nullable columns beside device access; going back drops them.

Revision ID: nc_0007_olt_writing
Revises: nc_0006_device_checks
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nc_0007_olt_writing"
down_revision = "nc_0006_device_checks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netctrl"


def upgrade() -> None:
    op.add_column("device_access", sa.Column("writing", sa.String(120)), schema=_SCHEMA)
    op.add_column(
        "device_access",
        sa.Column("unsaved_since", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("device_access", "unsaved_since", schema=_SCHEMA)
    op.drop_column("device_access", "writing", schema=_SCHEMA)
