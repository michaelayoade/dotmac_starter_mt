"""A failed export says why.

Revision ID: rp_0008_export_note
Revises: rp_0007_chosen_rows
"""

from __future__ import annotations

from alembic import op

revision = "rp_0008_export_note"
down_revision = "rp_0007_chosen_rows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mod_reporting.export_records ADD COLUMN note varchar(200)")


def downgrade() -> None:
    op.execute("ALTER TABLE mod_reporting.export_records DROP COLUMN note")
