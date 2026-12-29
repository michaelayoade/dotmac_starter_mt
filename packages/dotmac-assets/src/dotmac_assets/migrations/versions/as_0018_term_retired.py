"""A book term can be retired and brought back.

Revision ID: as_0018_term_retired
Revises: as_0017_sale_invoice
"""

from __future__ import annotations

from alembic import op

revision = "as_0018_term_retired"
down_revision = "as_0017_sale_invoice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mod_assets.asset_book_terms ADD COLUMN retired_on DATE")


def downgrade() -> None:
    op.execute("ALTER TABLE mod_assets.asset_book_terms DROP COLUMN retired_on")
