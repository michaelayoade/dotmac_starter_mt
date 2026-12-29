"""Money paid to the tax office, against a filing period.

Revision ID: tx_0008_payments
Revises: tx_0007_filing_periods
Create Date: 2026-12-26

One new table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0008_payments"
down_revision = "tx_0007_filing_periods"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"
_AMOUNT = sa.Numeric(20, 6)


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    op.create_table(
        "tax_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("return_id", sa.Uuid(), nullable=False),
        sa.Column("obligation_id", sa.Uuid(), nullable=False),
        sa.Column("bank_account_id", sa.Uuid(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(160), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("tax_amount", _AMOUNT, nullable=False),
        sa.Column("penalty_amount", _AMOUNT, nullable=False),
        sa.Column("interest_amount", _AMOUNT, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reversed_on", sa.Date(), nullable=True),
        sa.Column("recorded_by_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            ["mod_tax.tax_returns.tenant_id", "mod_tax.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_payments_return",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                "mod_tax.tax_filing_obligations.tenant_id",
                "mod_tax.tax_filing_obligations.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_payments_period",
        ),
        sa.CheckConstraint(
            "tax_amount >= 0 AND penalty_amount >= 0 AND interest_amount >= 0 "
            "AND tax_amount + penalty_amount + interest_amount > 0",
            name="ck_tax_payments_amounts",
        ),
        sa.CheckConstraint(
            "status IN ('recorded','reversed')", name="ck_tax_payments_status"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tax_payments_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_tax_payments_live_ref",
        "tax_payments",
        ["tenant_id", "obligation_id", "reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'recorded'"),
    )
    op.execute(
        """
        ALTER TABLE mod_tax.tax_payments ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.tax_payments FORCE ROW LEVEL SECURITY;
        CREATE POLICY tax_payments_tenant_isolation ON mod_tax.tax_payments USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_tax.tax_payments TO app_user;
        """
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM mod_tax.tax_payments)")
    ):
        raise RuntimeError("cannot downgrade tx_0008: payments are recorded")
    op.drop_table("tax_payments", schema=_SCHEMA)
