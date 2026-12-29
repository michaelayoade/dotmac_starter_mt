"""py_0017_pay_take_backs: why a loan takes pay back.

Revision ID: py_0017_pay_take_backs
Revises: py_0016_pay_differences
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0017_pay_take_backs"
down_revision = "py_0016_pay_differences"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.create_table(
        "pay_take_backs",
        sa.Column("loan_id", sa.Uuid(), nullable=False),
        sa.Column("payslip_id", sa.Uuid(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("part_paid", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("part_due", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("days_counted", sa.Integer(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "loan_id"],
            ["mod_payroll.loans.tenant_id", "mod_payroll.loans.id"],
            name="fk_pay_take_backs_loan_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_pay_take_backs_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_take_backs_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "loan_id", name="uq_pay_take_backs"),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_payroll.pay_take_backs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_take_backs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_take_backs_tenant_isolation ON mod_payroll.pay_take_backs "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Written once, with its draft loan.
    op.execute("GRANT SELECT, INSERT ON mod_payroll.pay_take_backs TO app_user")


def downgrade() -> None:
    op.drop_table("pay_take_backs", schema=_SCHEMA)
