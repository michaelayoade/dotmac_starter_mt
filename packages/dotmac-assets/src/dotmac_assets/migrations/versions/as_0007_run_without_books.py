"""A write-off run in an application without books names no accounts.

Revision ID: as_0007_run_without_books
Revises: as_0006_another_price
"""

from __future__ import annotations

from alembic import op

revision = "as_0007_run_without_books"
down_revision = "as_0006_another_price"
branch_labels = None
depends_on = None

_TABLE = "mod_assets.write_off_lines"


def upgrade() -> None:
    for column in ("expense_account_id", "written_off_account_id"):
        op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN {column} DROP NOT NULL")


def downgrade() -> None:
    # refused by the database while a line without an account is kept
    for column in ("expense_account_id", "written_off_account_id"):
        op.execute(f"ALTER TABLE {_TABLE} ALTER COLUMN {column} SET NOT NULL")
