"""Who said a card line is in the opening balance, and what a refund takes of its
purchase and of the tax.

Revision ID: ex_0018_part_refunds
Revises: ex_0017_card_links

Additive. A refund kept before has no figures: it took the whole.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0018_part_refunds"
down_revision = "ex_0017_card_links"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_MONEY = sa.Numeric(20, 6)
_COLUMNS = (
    ("expense_card_lines", "opening_by_party_id", sa.Uuid()),
    ("expense_card_refunds", "share_booked", _MONEY),
    ("expense_card_refunds", "tax_taken", _MONEY),
)


def upgrade() -> None:
    for table, name, held in _COLUMNS:
        op.add_column(table, sa.Column(name, held), schema=_SCHEMA)


def downgrade() -> None:
    for table, name, _held in reversed(_COLUMNS):
        op.drop_column(table, name, schema=_SCHEMA)
