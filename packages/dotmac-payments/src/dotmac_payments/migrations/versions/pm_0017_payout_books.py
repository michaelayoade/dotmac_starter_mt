"""A payout says what the provider netted off, and why it is not in the books.

Revision ID: pm_0017_payout_books
Revises: pm_0019_report_connection
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0017_payout_books"
down_revision = "pm_0019_report_connection"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "provider_payouts"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("taken_off", sa.Numeric(20, 6), server_default="0", nullable=False),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("not_booked_why", sa.String(400), server_default="", nullable=False),
        schema=_SCHEMA,
    )
    op.execute(f"GRANT UPDATE (not_booked_why) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_column(_TABLE, "not_booked_why", schema=_SCHEMA)
    op.drop_column(_TABLE, "taken_off", schema=_SCHEMA)
