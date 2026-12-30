"""The words for taxes a daily total was taken in with (D-844).

Revision ID: ac_0024_total_words
Revises: ac_0023_total_vat
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0024_total_words"
down_revision = "ac_0023_total_vat"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TABLE = "received_totals"


def upgrade() -> None:
    op.add_column(
        _TABLE, sa.Column("tax_words", sa.JSON(), nullable=True), schema=_SCHEMA
    )
    op.execute(f"GRANT UPDATE (tax_words) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_column(_TABLE, "tax_words", schema=_SCHEMA)
