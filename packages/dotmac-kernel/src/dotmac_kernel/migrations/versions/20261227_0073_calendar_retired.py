"""A day from which a company calendar is retired; it stays.

Revision ID: 0073_calendar_retired
Revises: 0074_hold_own_only
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0073_calendar_retired"
down_revision = "0074_hold_own_only"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "company_calendars",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("company_calendars", "retired_on", schema="public")
