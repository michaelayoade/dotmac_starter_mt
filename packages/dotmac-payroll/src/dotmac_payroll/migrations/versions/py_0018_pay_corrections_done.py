"""py_0018_pay_corrections_done: who said pension and tax were set right.

Revision ID: py_0018_pay_corrections_done
Revises: py_0017_pay_take_backs
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0018_pay_corrections_done"
down_revision = "py_0017_pay_take_backs"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.create_table(
        "pay_corrections_done",
        sa.Column("loan_id", sa.Uuid(), nullable=False),
        sa.Column("words", sa.String(length=400), nullable=False),
        sa.Column("done_by", sa.Uuid(), nullable=False),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "loan_id"],
            ["mod_payroll.loans.tenant_id", "mod_payroll.loans.id"],
            name="fk_pay_corrections_done_loan_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_pay_corrections_done_tenant_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "loan_id", name="uq_pay_corrections_done"),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_payroll.pay_corrections_done ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_corrections_done FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_corrections_done_tenant_isolation "
        "ON mod_payroll.pay_corrections_done "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Said once.
    op.execute("GRANT SELECT, INSERT ON mod_payroll.pay_corrections_done TO app_user")


def downgrade() -> None:
    op.drop_table("pay_corrections_done", schema=_SCHEMA)
