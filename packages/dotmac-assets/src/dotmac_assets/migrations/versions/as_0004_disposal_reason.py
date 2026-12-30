"""A disposal's reason takes its own name, so that its form can ask it.

Revision ID: as_0004_disposal_reason
Revises: as_0003_valuations
"""

from __future__ import annotations

from alembic import op

revision = "as_0004_disposal_reason"
down_revision = "as_0003_valuations"
branch_labels = None
depends_on = None

_SCHEMA = "mod_assets"
_TABLE = "asset_disposals"


def upgrade() -> None:
    op.alter_column(_TABLE, "reason", new_column_name="disposal_reason", schema=_SCHEMA)


def downgrade() -> None:
    op.alter_column(_TABLE, "disposal_reason", new_column_name="reason", schema=_SCHEMA)
