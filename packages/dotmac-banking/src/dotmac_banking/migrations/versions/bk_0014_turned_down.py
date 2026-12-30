"""On each bank line, the suggestions a person turned down.

Revision ID: bk_0014_turned_down
Revises: bk_0013_claim_note

One empty column. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0014_turned_down"
down_revision = "bk_0013_claim_note"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_statement_lines",
        sa.Column("turned_down", sa.JSON(), nullable=True),
        schema="mod_banking",
    )


def downgrade() -> None:
    op.drop_column("bank_statement_lines", "turned_down", schema="mod_banking")
