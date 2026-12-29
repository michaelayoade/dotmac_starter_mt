"""A draft journal keeps who asked to void it, when and why.

Revision ID: ac_0028_journal_void_asked
Revises: ac_0027_journal_old_number
Create Date: 2026-12-27

Where somebody else must approve voiding, one person asks and another voids.
All three are said or none. The guard of voiding stays: it lets only the status
and the time of change differ, so a void journal keeps what was asked.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0028_journal_void_asked"
down_revision = "ac_0027_journal_old_number"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_CHECK = "ck_journal_entries_void_asked"
_ALL_OR_NONE = (
    "(void_asked_by IS NULL) = (void_asked_at IS NULL) AND "
    "(void_asked_by IS NULL) = (void_reason IS NULL)"
)


def upgrade() -> None:
    for name, kind in (
        ("void_asked_by", sa.String(255)),
        ("void_asked_at", sa.DateTime(timezone=True)),
        ("void_reason", sa.Text()),
    ):
        op.add_column("journal_entries", sa.Column(name, kind), schema=_SCHEMA)
    op.create_check_constraint(_CHECK, "journal_entries", _ALL_OR_NONE, schema=_SCHEMA)


def downgrade() -> None:
    op.drop_constraint(_CHECK, "journal_entries", schema=_SCHEMA)
    for name in ("void_reason", "void_asked_at", "void_asked_by"):
        op.drop_column("journal_entries", name, schema=_SCHEMA)
