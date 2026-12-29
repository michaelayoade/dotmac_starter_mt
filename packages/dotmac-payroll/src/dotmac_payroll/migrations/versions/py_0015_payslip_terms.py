"""py_0015_payslip_terms: what each payslip was worked out with.

Revision ID: py_0015_payslip_terms
Revises: py_0014_write_offs_undone
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0015_payslip_terms"
down_revision = "py_0014_write_offs_undone"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.create_table(
        "payslip_terms",
        sa.Column("payslip_id", sa.Uuid(), nullable=False),
        sa.Column("worked_with", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_payslip_terms_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payslip_terms_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "payslip_id", name="uq_payslip_terms"),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_payroll.payslip_terms ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.payslip_terms FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY payslip_terms_tenant_isolation ON mod_payroll.payslip_terms "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Written once: no update, no delete.
    op.execute("GRANT SELECT, INSERT ON mod_payroll.payslip_terms TO app_user")


def downgrade() -> None:
    op.drop_table("payslip_terms", schema=_SCHEMA)
