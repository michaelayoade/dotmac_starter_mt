"""Who counted, and who approved: a count can ask for a second person.

Revision ID: iv_0012_count_second_person
Revises: iv_0011_transit_store
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0012_count_second_person"
down_revision = "iv_0011_transit_store"
branch_labels = None
depends_on = None

_TABLE = "stock_documents"
_SCHEMA = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("approved_by_ref", sa.String(36), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("counted_by", sa.Text(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "counted_by", schema=_SCHEMA)
    op.drop_column(_TABLE, "approved_by_ref", schema=_SCHEMA)
