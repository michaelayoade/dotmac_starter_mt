"""The audit is add-and-read only for every application login, on PostgreSQL."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/app_check"))

from dotmac_app_check import database

AUDIT_TABLES = ("public.audit_events", "public.platform_audit_events")

_RUNTIME_LOGINS = """
SELECT rolname FROM pg_roles
WHERE rolname !~ '^pg_' AND NOT rolsuper AND NOT rolbypassrls
"""


def test_every_table_named_audit_is_covered_here(admin_engine: sa.Engine) -> None:
    with admin_engine.connect() as db:
        found = db.execute(
            sa.text(
                "SELECT schemaname || '.' || tablename FROM pg_tables "
                "WHERE tablename ~ 'audit' ORDER BY 1"
            )
        ).scalars()
        assert tuple(found) == AUDIT_TABLES


def test_no_application_login_can_change_or_remove_audit_lines(
    admin_engine: sa.Engine,
) -> None:
    with admin_engine.connect() as db:
        logins = db.execute(sa.text(_RUNTIME_LOGINS)).scalars().all()
    assert {"app_user", "platform_api"} <= set(logins)
    url = admin_engine.url.render_as_string(hide_password=False)
    assert database.snapshot(url, logins)["audit_writes"] == []


@pytest.mark.parametrize("table", AUDIT_TABLES)
@pytest.mark.parametrize("verb", ["UPDATE {} SET action = 'x'", "DELETE FROM {}"])
def test_the_application_user_is_refused_by_the_database(
    admin_engine: sa.Engine, table: str, verb: str
) -> None:
    with admin_engine.connect() as db:
        db.execute(sa.text("SET ROLE app_user"))
        with pytest.raises(sa.exc.ProgrammingError, match="permission denied"):
            db.execute(sa.text(verb.format(table)))
