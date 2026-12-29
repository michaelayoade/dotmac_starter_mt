"""An asset's cost as booked, beside the cost a revaluation may change.

Revision ID: as_0008_booked_cost
Revises: as_0007_run_without_books
"""

from __future__ import annotations

from alembic import op

revision = "as_0008_booked_cost"
down_revision = "as_0007_run_without_books"
branch_labels = None
depends_on = None

_TABLE = "mod_assets.asset_books"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN booked_cost NUMERIC(20, 6)")
    # every company's rows: forced row security would hide them from the owner
    op.execute(f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"UPDATE {_TABLE} SET booked_cost = cost")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN booked_cost SET NOT NULL")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN booked_cost")
