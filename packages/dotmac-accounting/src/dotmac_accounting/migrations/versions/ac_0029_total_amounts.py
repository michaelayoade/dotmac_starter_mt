"""What a daily total says apart from its documents' ids is kept (D-1801).

Revision ID: ac_0029_total_amounts
Revises: ac_0028_journal_void_asked
Create Date: 2026-12-28

Two new columns, empty for what arrived before: such a total is compared by its
whole content, as before. The application may change the second one only.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0029_total_amounts"
down_revision = "ac_0028_journal_void_asked"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TABLE = "received_totals"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("amounts_fingerprint", sa.String(64), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("same_amounts_seen_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )
    op.execute(f"GRANT UPDATE (same_amounts_seen_on) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.execute(
        f"REVOKE UPDATE (same_amounts_seen_on) ON {_SCHEMA}.{_TABLE} FROM app_user"
    )
    op.drop_column(_TABLE, "same_amounts_seen_on", schema=_SCHEMA)
    op.drop_column(_TABLE, "amounts_fingerprint", schema=_SCHEMA)
