"""When reading a vehicle's tracker began: nothing older is asked for.

Revision ID: as_0020_positions_from
Revises: as_0022_told_cost
"""

from __future__ import annotations

from alembic import op

revision = "as_0020_positions_from"
down_revision = "as_0022_told_cost"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE mod_assets.vehicles ADD COLUMN positions_from "
        "TIMESTAMP WITH TIME ZONE"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE mod_assets.vehicles DROP COLUMN positions_from")
