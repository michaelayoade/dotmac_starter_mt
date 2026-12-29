"""A stock count can be approved before it is booked.

Revision ID: iv_0010_count_approval
Revises: iv_0009_place_holders
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0010_count_approval"
down_revision = "iv_0009_place_holders"
branch_labels = None
depends_on = None

_TABLE = "stock_documents"
_SCHEMA = "mod_inventory"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("approved_on", sa.Date(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE,
        sa.Column("approved_digest", sa.String(64), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "approved_digest", schema=_SCHEMA)
    op.drop_column(_TABLE, "approved_on", schema=_SCHEMA)
