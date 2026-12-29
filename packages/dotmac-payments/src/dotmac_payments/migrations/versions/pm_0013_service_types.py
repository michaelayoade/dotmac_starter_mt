"""Service types kept per connection, and a note on a booked reference.

Revision ID: pm_0013_service_types
Revises: pm_0012_ask_payer
Create Date: 2026-12-27

One new table and one new column; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0013_service_types"
down_revision = "pm_0012_ask_payer"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"


def upgrade() -> None:
    op.add_column(
        "payment_references",
        sa.Column("note", sa.String(500), nullable=True),
        schema=_SCHEMA,
    )
    op.create_table(
        "payment_service_types",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("money", sa.String(10), nullable=False),
        sa.Column("biller", sa.String(120), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("number", sa.String(64), nullable=False),
        sa.Column("pays", sa.String(160), nullable=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_by_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_by", sa.String(200), nullable=True),
        sa.Column("compared_with", sa.String(200), nullable=True),
        sa.Column("confirmed_for", sa.String(400), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_payment_service_types_tenant_id"
        ),
        sa.CheckConstraint(
            "status IN ('active','stopped')", name="ck_payment_service_types_status"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_payment_service_types_active",
        "payment_service_types",
        ["tenant_id", "connection_id", "number"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.execute(
        """
        ALTER TABLE mod_payments.payment_service_types ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_payments.payment_service_types FORCE ROW LEVEL SECURITY;
        CREATE POLICY payment_service_types_tenant_isolation ON mod_payments.payment_service_types USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_payments.payment_service_types TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("payment_service_types", schema=_SCHEMA)
    op.drop_column("payment_references", "note", schema=_SCHEMA)
