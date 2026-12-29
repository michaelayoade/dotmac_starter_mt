"""A book told to count less keeps the amount that was said.

Revision ID: as_0022_told_cost
Revises: as_0021_years_and_confirming
"""

from __future__ import annotations

from alembic import op

revision = "as_0022_told_cost"
down_revision = "as_0021_years_and_confirming"
branch_labels = None
depends_on = None

_T = "mod_assets.asset_books"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {_T} ADD COLUMN told_cost NUMERIC(20, 6)")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_T} DROP COLUMN told_cost")
