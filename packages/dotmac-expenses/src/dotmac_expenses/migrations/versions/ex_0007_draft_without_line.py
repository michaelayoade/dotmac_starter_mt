"""A draft claim may have no line yet; handing one in still needs an amount.

Revision ID: ex_0007_draft_without_line
Revises: ex_0006_claim_line_work
Create Date: 2026-12-26
"""

from __future__ import annotations

from alembic import op

revision = "ex_0007_draft_without_line"
down_revision = "ex_0006_claim_line_work"
branch_labels = None
depends_on = None

_TABLE = "mod_expenses.expense_claims"
_NAME = "ck_expense_claims_positive_claimed"


def _check(expression: str) -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT {_NAME}")
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_NAME} CHECK ({expression})")


def upgrade() -> None:
    _check(
        "total_claimed_amount > 0 OR (total_claimed_amount = 0 "
        "AND status IN ('draft', 'cancelled'))"
    )


def downgrade() -> None:
    _check("total_claimed_amount > 0")
