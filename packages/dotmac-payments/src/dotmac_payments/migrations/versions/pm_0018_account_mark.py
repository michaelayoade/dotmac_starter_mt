"""Which account an ask or a reference was begun on.

Revision ID: pm_0018_account_mark
Revises: pm_0017_reference_connection

One empty column on each. A row without it is never ended by a provider's
"not there".
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0018_account_mark"
down_revision = "pm_0017_reference_connection"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLES = ("payment_intents", "payment_references")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("account_mark", sa.String(64)), schema=_SCHEMA)


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "account_mark", schema=_SCHEMA)
