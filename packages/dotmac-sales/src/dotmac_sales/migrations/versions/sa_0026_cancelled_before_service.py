"""An order, and its lead, say whether it was cancelled before any of its
service began; old ones are filled from the order lines. The app may write the
new order column, and the addresses asked to confirm a yes (sa_0022 gave no
right to change an enquiry).

Revision ID: sa_0026_cancelled_before
Revises: sa_0025_tax_waits
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0026_cancelled_before"
down_revision = "sa_0025_tax_waits"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLES = ("leads", "sales_orders", "sales_order_lines")
# these two give the app UPDATE column by column; leads gives it whole
_CHANGED = (
    ("sales_orders", "cancelled_before_service"),
    (
        "lead_enquiries",
        "yes_asked_email, yes_asked_phone, yes_asked_at, updated_at",
    ),
)


def upgrade() -> None:
    for table in ("sales_orders", "leads"):
        op.add_column(
            table,
            sa.Column(
                "cancelled_before_service",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            schema=_SCHEMA,
        )
    for table, columns in _CHANGED:
        op.execute(f"GRANT UPDATE ({columns}) ON {_SCHEMA}.{table} TO app_user")
    # the owner is held by the row rules too: they are lifted for the one fill
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE mod_sales.sales_orders o SET cancelled_before_service = true "
        "WHERE o.status = 'cancelled' AND NOT EXISTS ("
        "SELECT 1 FROM mod_sales.sales_order_lines l "
        "WHERE l.tenant_id = o.tenant_id AND l.order_id = o.id "
        "AND l.status <> 'cancelled')"
    )
    op.execute(
        "UPDATE mod_sales.leads d SET cancelled_before_service = true "
        "WHERE EXISTS (SELECT 1 FROM mod_sales.sales_orders o "
        "WHERE o.tenant_id = d.tenant_id AND o.lead_id = d.id) AND NOT EXISTS ("
        "SELECT 1 FROM mod_sales.sales_orders o WHERE o.tenant_id = d.tenant_id "
        "AND o.lead_id = d.id AND NOT o.cancelled_before_service)"
    )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    # the order column's right goes with the column
    table, columns = _CHANGED[1]
    op.execute(f"REVOKE UPDATE ({columns}) ON {_SCHEMA}.{table} FROM app_user")
    for table in ("leads", "sales_orders"):
        op.drop_column(table, "cancelled_before_service", schema=_SCHEMA)
