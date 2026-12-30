"""Which bank accounts may be printed on invoices.

Revision ID: bk_0008_shown_on_invoices
Revises: bk_0007_private_accounts
Create Date: 2026-12-26

Every account starts unmarked. A private account can't be marked.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0008_shown_on_invoices"
down_revision = "bk_0007_private_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_accounts",
        sa.Column(
            "shown_on_invoices", sa.Boolean(), nullable=False, server_default="false"
        ),
        schema="mod_banking",
    )
    op.create_check_constraint(
        "ck_bank_accounts_private_not_shown",
        "bank_accounts",
        "NOT (is_private AND shown_on_invoices)",
        schema="mod_banking",
    )


def downgrade() -> None:
    op.drop_column("bank_accounts", "shown_on_invoices", schema="mod_banking")
