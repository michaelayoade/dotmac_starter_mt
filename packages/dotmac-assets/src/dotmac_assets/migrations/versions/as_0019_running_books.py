"""An opening may be of the ledger's own book: an asset already running.

Revision ID: as_0019_running_books
Revises: as_0018_yearly_method
"""

from __future__ import annotations

from alembic import op

revision = "as_0019_running_books"
down_revision = "as_0018_yearly_method"
branch_labels = None
depends_on = None

_S = "mod_assets"
_T = f"{_S}.asset_book_openings"


def upgrade() -> None:
    op.execute(f"""ALTER TABLE {_T}
        ALTER COLUMN book_kind_id DROP NOT NULL,
        ADD COLUMN category_id UUID,
        ADD CONSTRAINT fk_asset_book_openings_category
            FOREIGN KEY (tenant_id, category_id)
            REFERENCES {_S}.asset_categories (tenant_id, id) ON DELETE RESTRICT""")
    # never twice: an empty kind is not held by the index over asset and kind
    op.execute(
        f"CREATE UNIQUE INDEX uq_asset_book_openings_ledger ON {_T} "
        "(tenant_id, asset_id) WHERE status = 'confirmed' AND book_kind_id IS NULL"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX {_S}.uq_asset_book_openings_ledger")
    op.execute(f"ALTER TABLE {_T} DROP COLUMN category_id")
    # fails where an opening of the ledger's book exists
    op.execute(f"ALTER TABLE {_T} ALTER COLUMN book_kind_id SET NOT NULL")
