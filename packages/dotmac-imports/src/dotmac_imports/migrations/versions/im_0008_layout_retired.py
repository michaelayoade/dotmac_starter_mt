"""A column layout can be retired and brought back.

Revision ID: im_0008_layout_retired
Revises: im_0007_undo
"""

from __future__ import annotations

from alembic import op

revision = "im_0008_layout_retired"
down_revision = "im_0007_undo"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mod_imports.import_layouts ADD COLUMN retired_on DATE")


def downgrade() -> None:
    op.execute("ALTER TABLE mod_imports.import_layouts DROP COLUMN retired_on")
