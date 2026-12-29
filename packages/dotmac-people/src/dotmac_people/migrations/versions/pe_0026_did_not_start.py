"""pe_0026_did_not_start: a hire who never starts is ended the day before the
start day.

Revision ID: pe_0026_did_not_start
Revises: pe_0025_suspension_hold
"""

from __future__ import annotations

from alembic import op

revision = "pe_0026_did_not_start"
down_revision = "pe_0025_suspension_hold"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "employees"
_CHECK = "ck_employees_leaving_after_joining"


def _from(first: str) -> None:
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        f"date_of_leaving IS NULL OR date_of_leaving >= {first}",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    _from("date_of_joining - 1")


def downgrade() -> None:
    # somebody who never started is kept as ending on the start day
    op.execute(
        "UPDATE mod_people.employees SET date_of_leaving = date_of_joining"
        " WHERE date_of_leaving < date_of_joining"
    )
    _from("date_of_joining")
