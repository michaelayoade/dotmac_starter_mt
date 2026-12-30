"""py_0008_road_payments: payments, settlements and their reversals are written
through payroll's commands only, and the database itself refuses the rest.

Revision ID: py_0008_road_payments
Revises: py_0007_loan_created
"""

from __future__ import annotations

from dotmac_kernel.command_guard import road_table_statements
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "py_0008_road_payments"
down_revision = "py_0007_loan_created"
branch_labels = None
REQUIRES = ("road_only.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_payroll"
_TABLES = (
    "payroll_payments",
    "payroll_liability_settlements",
    "payroll_settlement_reversals",
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table in _TABLES:
        for statement in road_table_statements(_SCHEMA, table):
            op.execute(statement)


def downgrade() -> None:
    # nothing to grant back: the app login never had DELETE on these
    for table in _TABLES:
        op.execute(f"DROP TRIGGER road_only ON {_SCHEMA}.{table}")
        op.execute(f"DROP TRIGGER road_only_truncate ON {_SCHEMA}.{table}")
