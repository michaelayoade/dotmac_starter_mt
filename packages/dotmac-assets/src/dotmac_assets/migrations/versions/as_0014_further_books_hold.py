"""A further book keeps its rest value percentage and names no account.

Revision ID: as_0014_further_books_hold
Revises: as_0013_book_kinds
"""

from __future__ import annotations

from alembic import op

revision = "as_0014_further_books_hold"
down_revision = "as_0013_book_kinds"
branch_labels = None
depends_on = None

_T = "mod_assets.asset_books"


def upgrade() -> None:
    op.execute(f"ALTER TABLE {_T} ADD COLUMN residual_percent NUMERIC(9, 4)")
    op.execute(
        f"ALTER TABLE {_T} ADD CONSTRAINT ck_asset_books_further_posts_nothing "
        "CHECK (book_kind_id IS NULL OR (asset_account_id IS NULL AND "
        "written_off_account_id IS NULL AND expense_account_id IS NULL AND "
        "gain_loss_account_id IS NULL AND impairment_account_id IS NULL))"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_T} DROP CONSTRAINT ck_asset_books_further_posts_nothing")
    op.execute(f"ALTER TABLE {_T} DROP COLUMN residual_percent")
