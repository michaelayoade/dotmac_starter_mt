"""`require_append_only_login` against the login actually connected.

Each case runs as its own login through SET SESSION AUTHORIZATION, inside a
transaction that is rolled back.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text

from tests.test_tenant_audit_log_prerequisite import _catalog

TABLE = "public.audit_events"
LOGIN = "proof_login"
BASE = (
    f"CREATE ROLE {LOGIN} LOGIN NOINHERIT",
    f"GRANT SELECT, INSERT ON {TABLE} TO {LOGIN}",
)


def _check(statements: tuple[str, ...], login: str = LOGIN) -> None:
    from dotmac_kernel.migrations.verify import require_append_only_login

    with _catalog(statements) as conn:
        conn.execute(text(f"SET LOCAL SESSION AUTHORIZATION {login}"))
        require_append_only_login(conn)


@pytest.mark.parametrize("login", ("app_user", LOGIN))
def test_an_append_only_login_starts(login: str) -> None:
    _check(BASE, login)


def test_the_superuser_is_refused() -> None:
    from dotmac_kernel.migrations.verify import (
        AppendOnlyLoginError,
        require_append_only_login,
    )

    with _catalog() as conn:
        with pytest.raises(AppendOnlyLoginError, match="is a superuser"):
            require_append_only_login(conn)


MEMBER = ("CREATE ROLE proof_other NOLOGIN", f"GRANT proof_other TO {LOGIN}")


@pytest.mark.parametrize(
    ("statements", "reason"),
    (
        ((f"GRANT UPDATE ON {TABLE} TO {LOGIN}",), "may UPDATE"),
        ((f"GRANT UPDATE (details) ON {TABLE} TO {LOGIN}",), "UPDATE a column"),
        ((f"GRANT DELETE ON {TABLE} TO PUBLIC",), "may DELETE"),
        ((f"GRANT TRUNCATE ON {TABLE} TO {LOGIN}",), "may TRUNCATE"),
        ((f"GRANT TRIGGER ON {TABLE} TO {LOGIN}",), "TRIGGER"),
        # NOINHERIT: nothing is held until SET ROLE, which the login may do.
        ((*MEMBER, f"GRANT DELETE ON {TABLE} TO proof_other"), "may DELETE"),
        ((*MEMBER, f"ALTER TABLE {TABLE} OWNER TO proof_other"), "owns the table"),
        ((f"GRANT pg_write_all_data TO {LOGIN}",), "may UPDATE"),
        ((f"REVOKE INSERT ON {TABLE} FROM {LOGIN}",), "cannot add rows"),
    ),
)
def test_a_login_that_can_alter_history_is_refused(
    statements: tuple[str, ...], reason: str
) -> None:
    from dotmac_kernel.migrations.verify import AppendOnlyLoginError

    with pytest.raises(AppendOnlyLoginError, match=reason):
        _check((*BASE, *statements))


HISTORY = "public.audit_events_history"
KEPT = "public.audit_events_2025"


@pytest.mark.parametrize(
    ("statements", "reason"),
    (
        ((f"GRANT DELETE ON public.tenants TO {LOGIN}",), "may DELETE .public.tenants"),
        ((f"GRANT TRUNCATE ON public.tenants TO {LOGIN}",), "may TRUNCATE"),
        ((*MEMBER, "ALTER SCHEMA public OWNER TO proof_other"), "owns the schema"),
        (
            (
                f"CREATE TABLE {HISTORY} (id int)",
                f"GRANT UPDATE ON {HISTORY} TO {LOGIN}",
            ),
            "may UPDATE .public.audit_events_history",
        ),
    ),
)
def test_other_ways_of_losing_history_are_refused(
    statements: tuple[str, ...], reason: str
) -> None:
    from dotmac_kernel.migrations.verify import AppendOnlyLoginError

    with pytest.raises(AppendOnlyLoginError, match=reason):
        _check((*BASE, *statements))


def test_the_platform_login_may_delete_tenants_so_it_is_refused() -> None:
    from dotmac_kernel.migrations.verify import AppendOnlyLoginError

    with pytest.raises(AppendOnlyLoginError, match="public.tenants"):
        _check(BASE, "platform_api")


def test_a_set_aside_table_may_still_be_added_to() -> None:
    _check(
        (
            *BASE,
            f"CREATE TABLE {HISTORY} (id int)",
            f"GRANT SELECT, INSERT ON {HISTORY} TO {LOGIN}",
        )
    )


@pytest.mark.parametrize(
    ("statements", "reason"),
    (
        ((), "does not exist"),
        (
            (f"CREATE TABLE {KEPT} (id int)", f"GRANT DELETE ON {KEPT} TO {LOGIN}"),
            "may DELETE .public.audit_events_2025",
        ),
    ),
)
def test_a_named_history_table_is_checked(
    statements: tuple[str, ...], reason: str
) -> None:
    from dotmac_kernel.migrations.verify import (
        AppendOnlyLoginError,
        require_append_only_login,
    )

    with _catalog((*BASE, *statements)) as conn:
        conn.execute(text(f"SET LOCAL SESSION AUTHORIZATION {LOGIN}"))
        with pytest.raises(AppendOnlyLoginError, match=reason):
            require_append_only_login(conn, history_tables=("audit_events_2025",))


def _engine(variable: str):
    url = os.getenv(variable)
    if not url:
        pytest.skip(f"{variable} not set")
    return create_engine(url)


def test_a_worker_with_a_sound_login_starts() -> None:
    from dotmac_kernel.migrations.verify import require_append_only_login_or_exit

    require_append_only_login_or_exit(_engine("TEST_DATABASE_URL"))


def test_a_worker_is_stopped_past_a_hook_that_swallows_exceptions() -> None:
    """Celery logs and swallows `Exception` from `worker_init`."""
    from dotmac_kernel.migrations.verify import require_append_only_login_or_exit

    engine = _engine("TEST_MIGRATION_DATABASE_URL")
    with pytest.raises(SystemExit, match="is a superuser"):
        try:
            require_append_only_login_or_exit(engine)
        except Exception:  # what the signal dispatcher does
            pytest.fail("an ordinary exception would leave the worker running")


def test_a_worker_that_cannot_check_does_not_start() -> None:
    from dotmac_kernel.migrations.verify import require_append_only_login_or_exit

    engine = create_engine(
        "postgresql+psycopg://app_user@127.0.0.1:1/none",
        connect_args={"connect_timeout": 2},
    )
    with pytest.raises(SystemExit, match="could not be checked .OperationalError"):
        require_append_only_login_or_exit(engine)
