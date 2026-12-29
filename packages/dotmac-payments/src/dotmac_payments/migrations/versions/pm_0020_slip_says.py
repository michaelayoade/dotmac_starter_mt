"""What a payer says of their transfer: the day and the bank.

Revision ID: pm_0020_slip_says
Revises: pm_0017_payout_books

Two empty columns on the transfer slips. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0020_slip_says"
down_revision = "pm_0017_payout_books"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"
_TABLE = "payment_transfer_proofs"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("sent_on", sa.Date()), schema=_SCHEMA)
    op.add_column(_TABLE, sa.Column("sent_from", sa.String(100)), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column(_TABLE, "sent_from", schema=_SCHEMA)
    op.drop_column(_TABLE, "sent_on", schema=_SCHEMA)
