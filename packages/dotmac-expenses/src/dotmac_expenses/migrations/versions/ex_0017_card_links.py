"""Database keys between card lines and what explains them.

Revision ID: ex_0017_card_links
Revises: ex_0016_card_follow_ups

Additive. The keys between records are checked at commit: a card line and its
claim line or debt name each other.
"""

from __future__ import annotations

from alembic import op

revision = "ex_0017_card_links"
down_revision = "ex_0016_card_follow_ups"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_LINKS = (
    ("expense_card_lines", "claim_line_id", "expense_claim_lines"),
    ("expense_card_lines", "advance_id", "expense_cash_advances"),
    ("expense_card_lines", "matched_line_id", "expense_card_lines"),
    ("expense_claim_lines", "card_line_id", "expense_card_lines"),
    ("expense_cash_advances", "card_line_id", "expense_card_lines"),
    ("expense_advance_uses", "card_line_id", "expense_card_lines"),
    ("expense_card_refunds", "back_line_id", "expense_card_lines"),
    ("expense_card_refunds", "bought_line_id", "expense_card_lines"),
)
_HOLDER = "fk_expense_card_lines_holder"


def upgrade() -> None:
    for table, column, target in _LINKS:
        op.create_foreign_key(
            f"fk_{table}_{column}",
            table,
            target,
            ["tenant_id", column],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        )
    op.create_foreign_key(
        _HOLDER,
        "expense_card_lines",
        "parties",
        ["tenant_id", "holder_party_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        _HOLDER, "expense_card_lines", schema=_SCHEMA, type_="foreignkey"
    )
    for table, column, _target in reversed(_LINKS):
        op.drop_constraint(
            f"fk_{table}_{column}", table, schema=_SCHEMA, type_="foreignkey"
        )
