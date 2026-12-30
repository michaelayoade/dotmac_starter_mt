"""Which line a doubled statement line is the same as.

Revision ID: bk_0008_same_line
Revises: bk_0008_shown_on_invoices
Create Date: 2026-12-26

One new column; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0008_same_line"
down_revision = "bk_0008_shown_on_invoices"
branch_labels = None
depends_on = None

_SCHEMA = "mod_banking"


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    op.add_column(
        "bank_statement_lines",
        sa.Column("same_as_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_banking.bank_statement_lines "
            "WHERE same_as_id IS NOT NULL)"
        )
    ):
        raise RuntimeError("cannot downgrade bk_0008: doubled lines are tied")
    op.drop_column("bank_statement_lines", "same_as_id", schema=_SCHEMA)
