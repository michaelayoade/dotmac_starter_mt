"""A coverage check may be locked, and still never changed.

A row lock needs UPDATE on at least one column, so the application gets it on
``id``; the trigger refuses every update, ``id = id`` too.

Revision ID: qu_0004_check_lock
Revises: qu_0003_area_places
"""

from alembic import op

revision = "qu_0004_check_lock"
down_revision = "qu_0003_area_places"
branch_labels = None
depends_on = None

_TABLE = "mod_qual.coverage_checks"
_FUNCTION = "mod_qual.refuse_check_change"


def upgrade() -> None:
    op.execute(
        f"CREATE FUNCTION {_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'a coverage check is never changed'; END $$"
    )
    op.execute(
        f"CREATE TRIGGER coverage_checks_unchanged BEFORE UPDATE ON {_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}()"
    )
    op.execute(f"GRANT UPDATE (id) ON {_TABLE} TO app_user")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE (id) ON {_TABLE} FROM app_user")
    op.execute(f"DROP TRIGGER coverage_checks_unchanged ON {_TABLE}")
    op.execute(f"DROP FUNCTION {_FUNCTION}()")
