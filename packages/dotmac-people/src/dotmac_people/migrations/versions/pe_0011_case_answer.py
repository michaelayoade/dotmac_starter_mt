"""pe_0011_case_answer: the person's own answer to a discipline case, when the
case was opened to them and when they answered.

Revision ID: pe_0011_case_answer
Revises: pe_0010_lifted_suspension
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0011_case_answer"
down_revision = "pe_0010_lifted_suspension"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "discipline_cases"
_CHECK = "ck_discipline_cases_status"


def _states(*names: str) -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    listed = ", ".join(f"'{name}'" for name in names)
    op.create_check_constraint(_CHECK, _TABLE, f"status IN ({listed})", schema=_SCHEMA)


def upgrade() -> None:
    for column in (
        sa.Column("answer", sa.String(4000)),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)
    _states("draft", "opened", "answered", "decided", "closed")


def downgrade() -> None:
    # an answered case is one that is still open to the person
    op.execute(
        "UPDATE mod_people.discipline_cases SET status = 'opened'"
        " WHERE status = 'answered'"
    )
    _states("draft", "opened", "decided", "closed")
    for name in ("answered_at", "opened_at", "answer"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
