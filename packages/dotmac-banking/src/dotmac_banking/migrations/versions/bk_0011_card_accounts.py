"""A bank account may hold what is owed on a company card.

Revision ID: bk_0011_card_accounts
Revises: bk_0010_customer_accounts
Create Date: 2026-12-27

Every account that exists holds our money.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0011_card_accounts"
down_revision = "bk_0010_customer_accounts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_banking"


def upgrade() -> None:
    op.add_column(
        "bank_accounts",
        sa.Column("holds", sa.String(20), nullable=False, server_default="our_money"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_bank_accounts_holds",
        "bank_accounts",
        "holds IN ('our_money','owed_on_a_card')",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_bank_accounts_card_not_shown",
        "bank_accounts",
        "NOT (holds = 'owed_on_a_card' AND shown_on_invoices)",
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("ck_bank_accounts_card_not_shown", "ck_bank_accounts_holds"):
        op.drop_constraint(name, "bank_accounts", schema=_SCHEMA, type_="check")
    op.drop_column("bank_accounts", "holds", schema=_SCHEMA)
