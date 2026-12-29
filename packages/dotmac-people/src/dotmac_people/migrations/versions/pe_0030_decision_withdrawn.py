"""pe_0030_decision_withdrawn: a discipline decision can be withdrawn; the case
keeps it and says so, with why and when.

Revision ID: pe_0030_decision_withdrawn
Revises: pe_0027_staff_share
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0030_decision_withdrawn"
down_revision = "pe_0027_staff_share"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "discipline_cases"
_CHECK = "ck_discipline_cases_status"
_BEFORE = ("draft", "opened", "answered", "decided", "closed")


def _states(*names: str) -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    listed = ", ".join(f"'{name}'" for name in names)
    op.create_check_constraint(_CHECK, _TABLE, f"status IN ({listed})", schema=_SCHEMA)


def upgrade() -> None:
    for column in (
        sa.Column("withdrawn_why", sa.String(1000)),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    _states(*_BEFORE, "withdrawn")


def downgrade() -> None:
    # the step before knows no withdrawn case: the nearest is a closed one
    op.execute(
        "UPDATE mod_people.discipline_cases SET status = 'closed'"
        " WHERE status = 'withdrawn'"
    )
    _states(*_BEFORE)
    for name in ("withdrawn_at", "withdrawn_why"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
