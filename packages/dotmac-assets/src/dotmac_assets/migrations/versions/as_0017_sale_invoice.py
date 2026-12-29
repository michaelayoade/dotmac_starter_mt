"""A disposal keeps the draft of its sale's invoice.

Revision ID: as_0017_sale_invoice
Revises: as_0016_book_openings
"""

from __future__ import annotations

from alembic import op

revision = "as_0017_sale_invoice"
down_revision = "as_0016_book_openings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE mod_assets.asset_disposals ADD COLUMN invoice_draft_id UUID"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE mod_assets.asset_disposals DROP COLUMN invoice_draft_id")
