"""A yearly line keeps each of its years; a confirmation keeps its moment.

Revision ID: as_0021_years_and_confirming
Revises: as_0020_value_in_use
"""

from __future__ import annotations

from alembic import op

revision = "as_0021_years_and_confirming"
down_revision = "as_0020_value_in_use"
branch_labels = None
depends_on = None

_S = "mod_assets"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {_S}.write_off_lines ADD COLUMN years JSON")
    op.execute(
        f"ALTER TABLE {_S}.asset_book_kinds "
        "ADD COLUMN confirmed_at TIMESTAMP WITH TIME ZONE"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_S}.asset_book_kinds DROP COLUMN confirmed_at")
    op.execute(f"ALTER TABLE {_S}.write_off_lines DROP COLUMN years")
