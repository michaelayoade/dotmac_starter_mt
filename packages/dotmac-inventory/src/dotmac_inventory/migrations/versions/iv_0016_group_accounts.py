"""An item group may name its own ledger accounts; a movement line keeps the
"received, not yet billed" account of the delivery it is of.

Revision ID: iv_0016_group_accounts
Revises: iv_0014_used_for_a_sold_line
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "iv_0016_group_accounts"
down_revision = "iv_0014_used_for_a_sold_line"
branch_labels = None
depends_on = None

_TABLE = "item_categories"
_SCHEMA = "mod_inventory"
_ACCOUNTS = ("stock_account", "cost_account", "adjustment_account")
_LINES = "stock_document_lines"


def upgrade() -> None:
    op.add_column(
        _LINES, sa.Column("intake_account", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    for name in _ACCOUNTS:
        op.add_column(_TABLE, sa.Column(name, sa.Uuid(), nullable=True), schema=_SCHEMA)
        op.add_column(
            _TABLE,
            sa.Column(f"{name}_name", sa.String(200), nullable=True),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    op.drop_column(_LINES, "intake_account", schema=_SCHEMA)
    for name in _ACCOUNTS:
        op.drop_column(_TABLE, f"{name}_name", schema=_SCHEMA)
        op.drop_column(_TABLE, name, schema=_SCHEMA)
