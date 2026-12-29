"""The name of the device a tracked unit is listed by. Filled at its next
reading.

Revision ID: po_0004_unit_device_name
Revises: po_0003_hold_releases
"""

import sqlalchemy as sa

from alembic import op

revision = "po_0004_unit_device_name"
down_revision = "po_0003_hold_releases"
branch_labels = None
depends_on = None

_SCHEMA = "mod_pos"


def upgrade() -> None:
    op.add_column(
        "tracked_units",
        sa.Column("device_name", sa.String(128), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("tracked_units", "device_name", schema=_SCHEMA)
