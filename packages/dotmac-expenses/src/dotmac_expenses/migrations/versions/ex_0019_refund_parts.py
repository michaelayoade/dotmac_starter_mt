"""What one refund row answers of the money back and of the tax, where one line
answers several parts of a purchase.

Revision ID: ex_0019_refund_parts
Revises: ex_0018_part_refunds

Additive. A row kept before has no figures: it answered the whole line.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0019_refund_parts"
down_revision = "ex_0018_part_refunds"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_COLUMNS = ("back_booked", "tax_charged")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "expense_card_refunds",
            sa.Column(name, sa.Numeric(20, 6)),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("expense_card_refunds", name, schema=_SCHEMA)
