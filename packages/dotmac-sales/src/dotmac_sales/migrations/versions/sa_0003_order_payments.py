"""What was asked of billing for an order: deposits, their use, refunds.

Revision ID: sa_0003_order_payments
Revises: sa_0002_sales_orders
"""

import sqlalchemy as sa

from alembic import op

revision = "sa_0003_order_payments"
down_revision = "sa_0002_sales_orders"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_TABLE = f"{_SCHEMA}.order_payments"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "order_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.String(10), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("deposit_id", sa.Uuid(), nullable=True),
        sa.Column("settlement_ref", sa.Uuid(), nullable=False),
        sa.Column("invoice_ref", sa.Uuid(), nullable=True),
        sa.Column("received_reference", sa.String(120), nullable=True),
        sa.Column("refund_reason", sa.String(500), nullable=True),
        _moment("created_at"),
        _moment("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_sales_order_payments_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            [f"{_SCHEMA}.sales_orders.tenant_id", f"{_SCHEMA}.sales_orders.id"],
            ondelete="RESTRICT",
            name="fk_sales_order_payments_order",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "deposit_id"],
            [f"{_TABLE}.tenant_id", f"{_TABLE}.id"],
            ondelete="RESTRICT",
            name="fk_sales_order_payments_deposit",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_sales_order_payments_tenant_id"
        ),
        sa.CheckConstraint("amount > 0", name="ck_sales_order_payments_amount"),
        sa.CheckConstraint(
            "step IN ('deposit', 'use', 'refund')", name="ck_sales_order_payments_step"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_sales_order_payments_order",
        "order_payments",
        ["tenant_id", "order_id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_sales_order_payments_receipt",
        "order_payments",
        ["tenant_id", "received_reference"],
        unique=True,
        postgresql_where=sa.text("step = 'deposit'"),
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY order_payments_tenant_isolation ON {_TABLE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    # an entry is never changed or removed by the application
    op.execute(f"GRANT SELECT, INSERT ON {_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_table("order_payments", schema=_SCHEMA)
