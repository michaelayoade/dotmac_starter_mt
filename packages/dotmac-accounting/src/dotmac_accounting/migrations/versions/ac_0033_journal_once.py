"""A journal of a file keeps why it is another entry than one here (D-2475).

Revision ID: ac_0033_journal_once
Revises: ac_0032_total_counts
Create Date: 2026-12-29

The index finds a journal without an old number by its day, total and currency, so
that a file of a hundred thousand journals asks one short question for each. The
journals the file brings have an old number and are not in it.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0033_journal_once"
down_revision = "ac_0032_total_counts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_INDEX = "ix_journal_entries_said"


def upgrade() -> None:
    op.add_column(
        "journal_entries", sa.Column("another_entry", sa.Text()), schema=_SCHEMA
    )
    op.create_index(
        _INDEX,
        "journal_entries",
        ["tenant_id", "posting_date", "total_debit", "currency_code"],
        schema=_SCHEMA,
        postgresql_where=sa.text("old_number IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, "journal_entries", schema=_SCHEMA)
    op.drop_column("journal_entries", "another_entry", schema=_SCHEMA)
