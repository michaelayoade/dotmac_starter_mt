"""py_0010_leave_paid: a component may be worked out from leave approved to be
paid while employed, and a payslip says how many days of it it carries.

Revision ID: py_0010_leave_paid
Revises: py_0009_paid_outside_bank
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0010_leave_paid"
down_revision = "py_0009_paid_outside_bank"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_CHECK = "ck_component_sources_source"


def _sources(*values: str) -> None:
    op.drop_constraint(_CHECK, "component_sources", schema=_SCHEMA, type_="check")
    listed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint(
        _CHECK, "component_sources", f"source IN ({listed})", schema=_SCHEMA
    )


def upgrade() -> None:
    _sources("rate", "loans", "unused_leave", "leave_paid")
    op.add_column(
        "payslips",
        sa.Column("encashed_days", sa.Numeric(20, 6), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("payslips", "encashed_days", schema=_SCHEMA)
    _sources("rate", "loans", "unused_leave")
