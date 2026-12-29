"""An advance may be money paid twice, owed back (D-1925).

Revision ID: ex_0023_paid_twice
Revises: ex_0021_claims_paid_elsewhere

Only the CHECK on the kind of an advance widens. Downgrade is refused by the
check itself while such a row exists.
"""

from __future__ import annotations

from alembic import op

revision = "ex_0023_paid_twice"
down_revision = "ex_0021_claims_paid_elsewhere"
branch_labels = None
depends_on = None

_S = "mod_expenses"
_NAME = "ck_expense_cash_advances_private"
_OLD = (
    "kind = 'advance' OR (kind = 'private_card' AND card_line_id IS NOT NULL "
    "AND (status NOT IN ('paid_out', 'settled') OR approval_run_id IS NOT NULL "
    "OR said_by_party_id IS NOT DISTINCT FROM person_party_id))"
)


def _check(rule: str) -> None:
    op.drop_constraint(_NAME, "expense_cash_advances", schema=_S)
    op.create_check_constraint(_NAME, "expense_cash_advances", rule, schema=_S)


def upgrade() -> None:
    _check(f"{_OLD} OR kind = 'paid_twice'")


def downgrade() -> None:
    _check(_OLD)
