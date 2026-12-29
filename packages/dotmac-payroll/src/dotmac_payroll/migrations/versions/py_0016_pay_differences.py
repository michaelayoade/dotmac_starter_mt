"""py_0016_pay_differences: what a payslip pays of an earlier month.

Revision ID: py_0016_pay_differences
Revises: py_0015_payslip_terms
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0016_pay_differences"
down_revision = "py_0015_payslip_terms"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.create_table(
        "pay_differences",
        sa.Column("payslip_id", sa.Uuid(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("part_paid", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("part_due", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_pay_differences_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_differences_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "payslip_id", "period_start", name="uq_pay_differences"
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_payroll.pay_differences ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_differences FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_differences_tenant_isolation ON mod_payroll.pay_differences "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Written once, with its payslip.
    op.execute("GRANT SELECT, INSERT ON mod_payroll.pay_differences TO app_user")


def downgrade() -> None:
    op.drop_table("pay_differences", schema=_SCHEMA)
