"""A received claim keeps the same receipt found after its approval (D-1969).

Revision ID: ex_0024_same_receipt
Revises: ex_0023_paid_twice

Three nullable columns: what is shown, what was told and what a person said is
another expense. Nothing is filled in here: the job compares the rows.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0024_same_receipt"
down_revision = "ex_0023_paid_twice"
branch_labels = None
depends_on = None

_S = "mod_expenses"
_T = "expense_claims_received"
_COLUMNS = (
    ("same_receipt", sa.String(300)),
    ("same_receipt_seen", sa.JSON()),
    ("receipts_apart", sa.JSON()),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column(_T, sa.Column(name, kind, nullable=True), schema=_S)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column(_T, name, schema=_S)
