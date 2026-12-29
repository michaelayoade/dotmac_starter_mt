"""py_0012_run_checked: who looked a draft salary run over, for a run that was
drafted by nobody.

Revision ID: py_0012_run_checked
Revises: py_0011_own_loans
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0012_run_checked"
down_revision = "py_0011_own_loans"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.add_column(
        "payroll_runs",
        sa.Column("checked_by_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "payroll_runs",
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("payroll_runs", "checked_at", schema=_SCHEMA)
    op.drop_column("payroll_runs", "checked_by_id", schema=_SCHEMA)
