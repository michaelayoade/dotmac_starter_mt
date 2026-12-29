"""A payment made where no bank accounts are kept names none, and no ledger
account: its entry credits a role.

Downgrade refuses while such a payment exists.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0009_paid_outside_bank"
down_revision = "py_0008_road_payments"
branch_labels = None
depends_on = None

_TABLE = "payroll_payments"
_COLUMNS = ("bank_account_id", "cash_account_id")


def upgrade() -> None:
    for name in _COLUMNS:
        op.alter_column(
            _TABLE, name, existing_type=sa.Uuid(), nullable=True, schema="mod_payroll"
        )


def downgrade() -> None:
    for name in _COLUMNS:
        op.alter_column(
            _TABLE, name, existing_type=sa.Uuid(), nullable=False, schema="mod_payroll"
        )
