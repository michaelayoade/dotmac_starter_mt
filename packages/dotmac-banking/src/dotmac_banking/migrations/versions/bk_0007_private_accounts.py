"""A bank account whose statement lines are private.

Revision ID: bk_0007_private_accounts
Revises: bk_0006_bank_files
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0007_private_accounts"
down_revision = "bk_0006_bank_files"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bank_accounts",
        sa.Column("is_private", sa.Boolean(), nullable=False, server_default="false"),
        schema="mod_banking",
    )


def downgrade() -> None:
    op.drop_column("bank_accounts", "is_private", schema="mod_banking")
