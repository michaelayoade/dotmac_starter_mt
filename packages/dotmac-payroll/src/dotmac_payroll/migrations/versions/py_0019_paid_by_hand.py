"""py_0019_paid_by_hand: what was paid outside payroll to a leaver, and a
correction of pension and tax turned back.

Revision ID: py_0019_paid_by_hand
Revises: py_0018_pay_corrections_done
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0019_paid_by_hand"
down_revision = "py_0018_pay_corrections_done"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_DONE = "pay_corrections_done"
_ONCE = "uq_pay_corrections_done"


def upgrade() -> None:
    op.add_column(
        _DONE,
        sa.Column(
            "turned_back", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        schema=_SCHEMA,
    )
    op.drop_constraint(_ONCE, _DONE, schema=_SCHEMA)
    op.create_unique_constraint(
        _ONCE, _DONE, ["tenant_id", "loan_id", "turned_back"], schema=_SCHEMA
    )
    op.create_table(
        "pay_paid_by_hand",
        sa.Column("employee_ref", sa.String(length=200), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("currency_code", sa.String(length=3), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=False),
        sa.Column("noted_by", sa.Uuid(), nullable=False),
        sa.Column("noted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_paid_by_hand_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "employee_ref", "period_start", name="uq_pay_paid_by_hand"
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_payroll.pay_paid_by_hand ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_paid_by_hand FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_paid_by_hand_tenant_isolation "
        "ON mod_payroll.pay_paid_by_hand "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Noted once.
    op.execute("GRANT SELECT, INSERT ON mod_payroll.pay_paid_by_hand TO app_user")


def downgrade() -> None:
    op.drop_table("pay_paid_by_hand", schema=_SCHEMA)
    op.drop_constraint(_ONCE, _DONE, schema=_SCHEMA)
    op.create_unique_constraint(_ONCE, _DONE, ["tenant_id", "loan_id"], schema=_SCHEMA)
    op.drop_column(_DONE, "turned_back", schema=_SCHEMA)
