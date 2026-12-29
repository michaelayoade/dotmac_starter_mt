"""Exports of chosen records keep which were chosen until they expire.

Revision ID: rp_0007_chosen_rows
Revises: rp_0006_general_reports
"""

from __future__ import annotations

from alembic import op

revision = "rp_0007_chosen_rows"
down_revision = "rp_0006_general_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mod_reporting.export_records ADD COLUMN chosen_ids jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE mod_reporting.export_records DROP COLUMN chosen_ids")
