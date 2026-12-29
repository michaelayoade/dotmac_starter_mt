"""Layouts read together, and month by month.

Revision ID: ac_0015_statement_packs
Revises: ac_0014_budgets
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0015_statement_packs"
down_revision = "ac_0014_budgets"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def upgrade() -> None:
    op.add_column(
        "statement_layouts",
        sa.Column("pack", sa.String(60), nullable=False, server_default=""),
        schema=_SCHEMA,
    )
    op.add_column(
        "statement_layouts",
        sa.Column("by_month", sa.Boolean(), nullable=False, server_default="false"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("statement_layouts", "by_month", schema=_SCHEMA)
    op.drop_column("statement_layouts", "pack", schema=_SCHEMA)
