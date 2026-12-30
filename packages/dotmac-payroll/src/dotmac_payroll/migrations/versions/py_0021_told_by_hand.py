"""py_0021_told_by_hand: a person's word that the borrower of a take-back was
told, and the hours a take-back asks for.

Revision ID: py_0021_told_by_hand
Revises: py_0020_paid_by_hand_back
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0021_told_by_hand"
down_revision = "py_0020_paid_by_hand_back"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_TOLD = "pay_told_by_hand"


def upgrade() -> None:
    op.add_column(
        "pay_take_backs",
        sa.Column(
            "hours",
            sa.Numeric(precision=20, scale=6),
            server_default="0",
            nullable=False,
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _TOLD,
        sa.Column("loan_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("day", sa.Date(), nullable=True),
        sa.Column("words", sa.String(length=400), nullable=False),
        sa.Column("said_by", sa.Uuid(), nullable=False),
        sa.Column("said_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "loan_id"],
            [f"{_SCHEMA}.loans.tenant_id", f"{_SCHEMA}.loans.id"],
            name="fk_pay_told_by_hand_loan_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_told_by_hand_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "loan_id", "number", name="uq_pay_told_by_hand"
        ),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TOLD} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TOLD} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TOLD}_tenant_isolation ON {_SCHEMA}.{_TOLD} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Added to, never changed.
    op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{_TOLD} TO app_user")


def downgrade() -> None:
    op.drop_table(_TOLD, schema=_SCHEMA)
    op.drop_column("pay_take_backs", "hours", schema=_SCHEMA)
