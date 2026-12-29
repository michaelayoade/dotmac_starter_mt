"""How invoices are paid, one choice per currency: billing's own (tenant plane).

One new table. No row changes and none copied: see ``mf_0022``.

Revision ID: bi_0053_invoice_setup
Revises: bi_0052_provider_returns
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0053_invoice_setup"
down_revision = "bi_0052_provider_returns"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "invoice_payment_choices"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("account_code", sa.String(60), nullable=True),
        sa.Column("cash", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("bank_name", sa.String(160), nullable=True),
        sa.Column("account_name", sa.String(160), nullable=True),
        sa.Column("number_end", sa.String(4), nullable=True),
        sa.Column("account_number", sa.String(34), nullable=True),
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
        ALTER TABLE mod_billing.invoice_payment_choices ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_billing.invoice_payment_choices FORCE ROW LEVEL SECURITY;
        CREATE POLICY invoice_payment_choices_tenant_isolation
            ON mod_billing.invoice_payment_choices
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_billing.invoice_payment_choices
            TO app_user;
        """
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    if op.get_bind().scalar(
        sa.text(f"SELECT EXISTS (SELECT 1 FROM {_SCHEMA}.{_TABLE})")  # noqa: S608
    ):
        raise RuntimeError("cannot downgrade bi_0053: its records exist")
    op.drop_table(_TABLE, schema=_SCHEMA)
