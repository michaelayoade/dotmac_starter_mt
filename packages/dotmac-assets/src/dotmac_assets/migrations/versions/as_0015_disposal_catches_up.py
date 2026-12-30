"""A disposal keeps the write-off it took itself, per book.

Revision ID: as_0015_disposal_catches_up
Revises: as_0014_further_books_hold
"""

from __future__ import annotations

from alembic import op

revision = "as_0015_disposal_catches_up"
down_revision = "as_0014_further_books_hold"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mod_assets.asset_disposals ADD COLUMN caught_up JSON")


def downgrade() -> None:
    op.execute("ALTER TABLE mod_assets.asset_disposals DROP COLUMN caught_up")
