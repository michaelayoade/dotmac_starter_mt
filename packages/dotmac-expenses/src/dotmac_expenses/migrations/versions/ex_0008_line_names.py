"""A claim line keeps the name of the visit, project and vehicle it names.

Revision ID: ex_0008_line_names
Revises: ex_0007_draft_without_line
"""

from __future__ import annotations

from alembic import op

revision = "ex_0008_line_names"
down_revision = "ex_0007_draft_without_line"
branch_labels = None
depends_on = None

_TABLE = "mod_expenses.expense_claim_lines"
_COLUMNS = ("visit_name", "project_name", "vehicle_name")


def upgrade() -> None:
    for name in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN {name} varchar(200)")


def downgrade() -> None:
    for name in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN {name}")
