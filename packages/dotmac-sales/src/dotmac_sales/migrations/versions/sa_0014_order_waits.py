"""An order may wait for its payment. Orders there already stay confirmed.

Revision ID: sa_0014_order_waits
Revises: sa_0013_lead_moments
"""

from __future__ import annotations

from alembic import op

revision = "sa_0014_order_waits"
down_revision = "sa_0013_lead_moments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def _check(statuses: str) -> None:
    op.drop_constraint("ck_sales_orders_status", "sales_orders", schema=_SCHEMA)
    op.create_check_constraint(
        "ck_sales_orders_status",
        "sales_orders",
        f"status IN ({statuses})",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    _check("'waiting_payment', 'confirmed', 'cancelled'")


def downgrade() -> None:
    _check("'confirmed', 'cancelled'")
