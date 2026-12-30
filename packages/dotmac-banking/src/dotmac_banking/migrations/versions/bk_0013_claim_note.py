"""On each claim of a payment, the name of the note of that money at the bank.

Revision ID: bk_0013_claim_note
Revises: bk_0012_confirmed_accounts

One empty column. No row changes: nothing paid before is noted afterwards.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0013_claim_note"
down_revision = "bk_0012_confirmed_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payment_claims",
        sa.Column("note_ref", sa.String(200), nullable=True),
        schema="mod_banking",
    )


def downgrade() -> None:
    op.drop_column("payment_claims", "note_ref", schema="mod_banking")
