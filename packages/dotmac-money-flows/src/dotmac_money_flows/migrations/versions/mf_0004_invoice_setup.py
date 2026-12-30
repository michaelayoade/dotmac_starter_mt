"""How invoices are paid, and the charges that wait for one.

Revision ID: mf_0004_invoice_setup
Revises: mf_0003_settle_discharge_list
Create Date: 2026-12-26

Two new tables. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0004_invoice_setup"
down_revision = "mf_0003_settle_discharge_list"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    op.create_table(
        "invoice_payment_choices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("account_code", sa.String(60), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_invoice_payment_choices_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "currency_code", name="uq_invoice_payment_choices_currency"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_mflows.invoice_payment_choices ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_mflows.invoice_payment_choices FORCE ROW LEVEL SECURITY;
        CREATE POLICY invoice_payment_choices_tenant_isolation ON mod_mflows.invoice_payment_choices
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_mflows.invoice_payment_choices TO app_user;
        """
    )
    op.create_table(
        "waiting_charges",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(400), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tried_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("source_system", sa.String(80), nullable=False),
        sa.Column("source_kind", sa.String(80), nullable=False),
        sa.Column("source_fact_id", sa.String(160), nullable=False),
        sa.Column("source_fact_version", sa.String(80), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_waiting_charges_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_kind",
            "source_fact_id",
            "source_fact_version",
            name="uq_waiting_charges_source",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_mflows.waiting_charges ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_mflows.waiting_charges FORCE ROW LEVEL SECURITY;
        CREATE POLICY waiting_charges_tenant_isolation ON mod_mflows.waiting_charges
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_mflows.waiting_charges TO app_user;
        """
    )


def downgrade() -> None:
    for table in ("waiting_charges", "invoice_payment_choices"):
        if op.get_bind().scalar(
            sa.text(f"SELECT EXISTS (SELECT 1 FROM mod_mflows.{table})")  # noqa: S608
        ):
            raise RuntimeError("cannot downgrade mf_0004: its records exist")
        op.drop_table(table, schema=_SCHEMA)
