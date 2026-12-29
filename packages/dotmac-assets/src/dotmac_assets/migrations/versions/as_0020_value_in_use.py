"""An assessment may also say the value in use: a loss counts the higher.

Revision ID: as_0020_value_in_use
Revises: as_0019_running_books
"""

from __future__ import annotations

from alembic import op

revision = "as_0020_value_in_use"
down_revision = "as_0019_running_books"
branch_labels = None
depends_on = None

_T = "mod_assets.asset_valuations"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {_T} ADD COLUMN value_in_use NUMERIC(20, 6)")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_T} DROP COLUMN value_in_use")
