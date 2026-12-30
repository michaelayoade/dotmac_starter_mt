"""A refused booking keeps its entry, so that it can be booked again.

Revision ID: ac_0022_refused_entry
Revises: ac_0021_month_checks_asked
Create Date: 2026-12-27

One new column, empty for what was refused before; no row changes. The table's
rights and row level security (ac_0007) cover it.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0022_refused_entry"
down_revision = "ac_0021_month_checks_asked"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def upgrade() -> None:
    op.add_column(
        "refused_bookings", sa.Column("entry", sa.JSON(), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("refused_bookings", "entry", schema=_SCHEMA)
