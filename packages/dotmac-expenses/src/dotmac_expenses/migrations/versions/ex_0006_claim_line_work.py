"""A claim line may name a visit and a project.

Revision ID: ex_0006_claim_line_work
Revises: ex_0005_advances_and_payees
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ex_0006_claim_line_work"
down_revision = "ex_0005_advances_and_payees"
branch_labels = None
depends_on = None

_SCHEMA = "mod_expenses"
_TABLE = "expense_claim_lines"


def upgrade() -> None:
    for name in ("visit_id", "project_id", "vehicle_id"):
        op.add_column(_TABLE, sa.Column(name, sa.Uuid(), nullable=True), schema=_SCHEMA)
    op.create_index(
        "ix_expense_claim_lines_project",
        _TABLE,
        ["tenant_id", "project_id"],
        schema=_SCHEMA,
    )


    op.create_index(
        "ix_expense_claim_lines_vehicle",
        _TABLE,
        ["tenant_id", "vehicle_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_expense_claim_lines_vehicle", _TABLE, schema=_SCHEMA)
    op.drop_index("ix_expense_claim_lines_project", _TABLE, schema=_SCHEMA)
    for name in ("vehicle_id", "project_id", "visit_id"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
