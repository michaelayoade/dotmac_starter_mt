"""The words printed for an account customers may transfer to.

Revision ID: bk_0010_customer_accounts
Revises: bk_0009_road_triggers
Create Date: 2026-12-27

Three empty columns. An account marked before is offered to nobody until it is
offered again by its action.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "bk_0010_customer_accounts"
down_revision = "bk_0009_road_triggers"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("printed_account_name", 200),
    ("printed_bank_name", 200),
    ("printed_routing_code", 40),
)


def upgrade() -> None:
    for name, length in _COLUMNS:
        op.add_column(
            "bank_accounts",
            sa.Column(name, sa.String(length), nullable=True),
            schema="mod_banking",
        )


def downgrade() -> None:
    for name, _ in _COLUMNS:
        op.drop_column("bank_accounts", name, schema="mod_banking")
