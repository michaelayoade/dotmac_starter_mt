"""An order keeps the number it had where it came from, and in words what it
had there already.

Revision ID: pc_0018_order_old_number
Revises: pc_0015_between_apps
Create Date: 2026-12-27

Once among the supplier's orders that still stand. pc_0016 is reserved and
pc_0017 is on another branch; hang this behind whatever joins first.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pc_0018_order_old_number"
down_revision = "pc_0015_between_apps"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"
_STANDS = "old_number IS NOT NULL AND old_number <> '' AND status <> 'cancelled'"


def upgrade() -> None:
    op.add_column(
        "purchase_orders", sa.Column("old_number", sa.String(80)), schema=_SCHEMA
    )
    op.add_column(
        "purchase_orders", sa.Column("old_order_figures", sa.Text()), schema=_SCHEMA
    )
    op.create_index(
        "uq_purchase_orders_old_number",
        "purchase_orders",
        ["tenant_id", "supplier_party_id", "old_number"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_STANDS),
    )


def downgrade() -> None:
    op.drop_index("uq_purchase_orders_old_number", "purchase_orders", schema=_SCHEMA)
    op.drop_column("purchase_orders", "old_order_figures", schema=_SCHEMA)
    op.drop_column("purchase_orders", "old_number", schema=_SCHEMA)
