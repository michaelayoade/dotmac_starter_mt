"""ur_0009_month_settled: that a month of use is settled, kept apart from the
result of the last calculation.

Only adds two empty columns; no row is rewritten. A month settled before is
still known by its state and is stamped before anything else is written on it.

Revision ID: ur_0009_month_settled
Revises: ur_0008_top_up_lapsed
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ur_0009_month_settled"
down_revision = "ur_0008_top_up_lapsed"
branch_labels = None
depends_on = None

_S = "mod_usage_rate"


def upgrade() -> None:
    op.add_column(
        "usage_months",
        sa.Column("settled_on", sa.DateTime(timezone=True), nullable=True),
        schema=_S,
    )
    op.add_column(
        "usage_months",
        sa.Column("settled_as", sa.String(16), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("usage_months", "settled_as", schema=_S)
    op.drop_column("usage_months", "settled_on", schema=_S)
