"""A journal keeps the number it had where it came from.

Revision ID: ac_0027_journal_old_number
Revises: ac_0026_opening_words
Create Date: 2026-12-27

Once among the journals that still stand: a void or reversed one is not in the
way of its corrected copy.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0027_journal_old_number"
down_revision = "ac_0026_opening_words"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_STANDS = (
    "old_number IS NOT NULL AND old_number <> '' AND status NOT IN ('VOID', 'REVERSED')"
)


def upgrade() -> None:
    op.add_column(
        "journal_entries", sa.Column("old_number", sa.String(50)), schema=_SCHEMA
    )
    op.create_index(
        "uq_journal_entries_old_number",
        "journal_entries",
        ["tenant_id", "old_number"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_STANDS),
    )


def downgrade() -> None:
    op.drop_index("uq_journal_entries_old_number", "journal_entries", schema=_SCHEMA)
    op.drop_column("journal_entries", "old_number", schema=_SCHEMA)
