"""Which connection a provider report came from.

Revision ID: pm_0019_report_connection
Revises: pm_0018_account_mark

One empty column. A report without it, about a reference never asked here, is
not asked anywhere.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0019_report_connection"
down_revision = "pm_0018_account_mark"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"


def upgrade() -> None:
    op.add_column(
        "provider_reports",
        sa.Column("connection_id", sa.Uuid()),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("provider_reports", "connection_id", schema=_SCHEMA)
