"""Who compared what a restored application sends, and when (D-2057).

Two columns added to the restore mark; nothing is changed. Going back drops
them: every confirmed restore then counts as not compared.

Revision ID: ig_0035_source_compared
Revises: ig_0032_telling_not_told
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0035_source_compared"
down_revision = "ig_0032_telling_not_told"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_source_marks"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("compared_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("compared_by", sa.Uuid(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "compared_by", schema=_SCHEMA)
    op.drop_column(_TABLE, "compared_at", schema=_SCHEMA)
