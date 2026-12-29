"""py_0020_paid_by_hand_back: a note of a payment by hand can be taken back by
an opposite row, and the month noted again.

Revision ID: py_0020_paid_by_hand_back
Revises: py_0019_paid_by_hand
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0020_paid_by_hand_back"
down_revision = "py_0019_paid_by_hand"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_NOTE = "pay_paid_by_hand"
_BACK = "pay_paid_by_hand_back"
_ONCE = "uq_pay_paid_by_hand"
_MONTH = ["tenant_id", "employee_ref", "period_start"]


def upgrade() -> None:
    op.add_column(
        _NOTE,
        sa.Column("number", sa.Integer(), server_default="1", nullable=False),
        schema=_SCHEMA,
    )
    op.drop_constraint(_ONCE, _NOTE, schema=_SCHEMA)
    op.create_unique_constraint(_ONCE, _NOTE, [*_MONTH, "number"], schema=_SCHEMA)
    op.create_table(
        _BACK,
        sa.Column("note_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("taken_by", sa.Uuid(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_pay_paid_by_hand_back_tenant_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "note_id", name="uq_pay_paid_by_hand_back"),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_BACK} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_BACK} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_BACK}_tenant_isolation ON {_SCHEMA}.{_BACK} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Added to, never changed.
    op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{_BACK} TO app_user")


def downgrade() -> None:
    op.drop_table(_BACK, schema=_SCHEMA)
    op.drop_constraint(_ONCE, _NOTE, schema=_SCHEMA)
    op.create_unique_constraint(_ONCE, _NOTE, _MONTH, schema=_SCHEMA)
    op.drop_column(_NOTE, "number", schema=_SCHEMA)
