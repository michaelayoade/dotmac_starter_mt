"""What a month not charged comes to.

Revision ID: ur_0005_month_amount
Revises: ur_0004_months
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0005_month_amount"
down_revision = "ur_0004_months"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage_rate"
_TABLE = "usage_months"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("amount", sa.Numeric(18, 2)), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("currency", sa.String(3)), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "currency", schema=_SCHEMA)
    op.drop_column(_TABLE, "amount", schema=_SCHEMA)
