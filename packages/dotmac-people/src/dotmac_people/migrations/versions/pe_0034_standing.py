"""pe_0034_standing: the word people read of where somebody stands (D-1641).

Revision ID: pe_0034_standing
Revises: pe_0033_work_mailbox
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0034_standing"
down_revision = "pe_0033_work_mailbox"
branch_labels = None
depends_on = None

_S = "mod_people"
_TABLE = f"{_S}.employees"
_WORDS = "standing IN ('not_started', 'works_here', 'away', 'has_left')"
#: From this table alone, by the database's day; the hourly job corrects what
#: this can't know (the company's day, leave during notice).
_FILL = f"""UPDATE {_TABLE} SET standing = CASE
    WHEN date_of_leaving < CURRENT_DATE
        OR date_of_leaving < date_of_joining
        OR (date_of_leaving IS NULL
            AND status IN ('RESIGNED', 'TERMINATED', 'RETIRED'))
        THEN 'has_left'
    WHEN status = 'DRAFT' OR date_of_joining > CURRENT_DATE THEN 'not_started'
    WHEN status IN ('ON_LEAVE', 'SUSPENDED') THEN 'away'
    ELSE 'works_here'
END"""  # noqa: S608 -- a fixed table name


def upgrade() -> None:
    op.add_column("employees", sa.Column("standing", sa.String(11)), schema=_S)
    # every company's rows: forced row security would hide them from the owner
    op.execute(f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(_FILL)
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.alter_column(
        "employees",
        "standing",
        nullable=False,
        server_default="not_started",
        schema=_S,
    )
    op.create_check_constraint("ck_employees_standing", "employees", _WORDS, schema=_S)


def downgrade() -> None:
    op.drop_constraint("ck_employees_standing", "employees", schema=_S, type_="check")
    op.drop_column("employees", "standing", schema=_S)
