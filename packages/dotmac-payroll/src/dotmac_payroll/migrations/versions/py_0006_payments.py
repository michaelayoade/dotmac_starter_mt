"""py_0006_payments: a payment is a record, and a settlement says whose money
paid it.

Settlements made before have no payment: nothing is filled in for them, they
have no entry and are taken back as before.

Revision ID: py_0006_payments
Revises: py_0005_payslips_loans
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0006_payments"
down_revision = "py_0005_payslips_loans"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_SETTLEMENTS = "payroll_liability_settlements"
_TENANT = "tenant_id = public.app_current_tenant_id()"


def upgrade() -> None:
    money = sa.Numeric(20, 6)
    op.create_table(
        "payroll_payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("public.tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("account_ref", sa.String(240), nullable=False),
        sa.Column("beneficiary_ref", sa.String(240), nullable=False),
        sa.Column("bank_account_id", sa.Uuid(), nullable=False),
        sa.Column("cash_account_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("unused", money, nullable=False),
        sa.Column("reference", sa.String(200), nullable=False),
        sa.Column("request_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("recorded_by_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reversed_on", sa.Date()),
        sa.Column("reversed_by_id", sa.Uuid()),
        sa.Column("reverse_reason", sa.String(500)),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payroll_payments_tenant_id_id"),
        sa.CheckConstraint(
            "kind IN ('salaries','statutory')", name="ck_payroll_payments_kind"
        ),
        sa.CheckConstraint(
            "status IN ('recorded','reversed')", name="ck_payroll_payments_status"
        ),
        sa.CheckConstraint(
            "amount >= 0 AND unused >= 0", name="ck_payroll_payments_amounts"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_payroll_payments_live_ref",
        "payroll_payments",
        ["tenant_id", "account_ref", "beneficiary_ref", "reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'recorded' AND kind = 'statutory'"),
    )
    table = f"{_SCHEMA}.payroll_payments"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY payroll_payments_tenant_isolation ON {table} "
        f"USING ({_TENANT}) WITH CHECK ({_TENANT})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO app_user")
    for name, key in (("payment_id", "payment"), ("used_by_id", "used_by")):
        op.add_column(_SETTLEMENTS, sa.Column(name, sa.Uuid()), schema=_SCHEMA)
        op.create_foreign_key(
            f"fk_{_SETTLEMENTS}_{key}",
            _SETTLEMENTS,
            "payroll_payments",
            ["tenant_id", name],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    for name, key in (("used_by_id", "used_by"), ("payment_id", "payment")):
        op.drop_constraint(f"fk_{_SETTLEMENTS}_{key}", _SETTLEMENTS, schema=_SCHEMA)
        op.drop_column(_SETTLEMENTS, name, schema=_SCHEMA)
    op.drop_table("payroll_payments", schema=_SCHEMA)
