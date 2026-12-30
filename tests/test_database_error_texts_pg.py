"""Database error texts keep no row values.

Real PostgreSQL, made-up values, temporary tables only.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import textwrap
import traceback

import pytest
from dotmac_kernel.database_errors import (
    clean_database_error,
    install_database_error_cleaning,
)
from psycopg.errors import CheckViolation
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import (
    DataError,
    IntegrityError,
    OperationalError,
    ProgrammingError,
    StatementError,
)
from sqlalchemy.ext.asyncio import create_async_engine

URL = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs PostgreSQL")

_TABLE = (
    "CREATE TEMP TABLE made_up (phone text CONSTRAINT ck_made_up_phone"
    " CHECK (phone LIKE '+%'), code text NOT NULL DEFAULT 'x',"
    " CONSTRAINT uq_made_up_code UNIQUE (code) DEFERRABLE INITIALLY DEFERRED)"
)


@pytest.fixture(scope="module")
def engine():
    install_database_error_cleaning()
    install_database_error_cleaning()  # safe to repeat
    made = create_engine(URL)  # does not hide parameters itself
    yield made
    made.dispose()


def _raised(engine, statement: str, kind: type, **values):
    with engine.connect() as connection:
        connection.execute(text(_TABLE))
        with pytest.raises(kind) as caught:
            connection.execute(text(statement), values)
    return caught.value


def _everything(error: BaseException) -> str:
    return "".join(
        [
            str(error),
            str(error.orig),
            repr(error.orig),
            *traceback.format_exception(error),
        ]
    )


def test_a_check_violation_keeps_names_and_no_value(engine) -> None:
    error = _raised(
        engine,
        "INSERT INTO made_up (phone, code) VALUES (:p, :c)",
        IntegrityError,
        p="canary-phone",
        c="canary-code",
    )
    said = _everything(error)
    assert "canary" not in said
    assert "DETAIL" not in said
    assert type(error.orig).__name__ == "CheckViolation"
    assert error.orig.sqlstate == "23514"
    assert error.orig.diag.constraint_name == "ck_made_up_phone"
    assert error.orig.diag.table_name == "made_up"
    assert '"made_up"' in str(error) and '"ck_made_up_phone"' in str(error)
    assert "INSERT INTO made_up" in str(error)


def test_a_value_with_a_new_line_is_gone_whole(engine) -> None:
    error = _raised(
        engine,
        "INSERT INTO made_up (phone) VALUES (:p)",
        IntegrityError,
        p="canary-first\ncanary-second",
    )
    assert "canary" not in _everything(error)


def test_a_unique_refusal_at_commit(engine) -> None:
    with engine.connect() as connection:
        connection.execute(text(_TABLE))
        for _ in range(2):
            connection.execute(
                text("INSERT INTO made_up (phone, code) VALUES ('+1', :c)"),
                {"c": "canary-twice"},
            )
        with pytest.raises(IntegrityError) as caught:
            connection.commit()
    assert "canary" not in _everything(caught.value)
    assert caught.value.orig.sqlstate == "23505"
    assert "uq_made_up_code" in str(caught.value)


def test_a_missing_value_keeps_the_column_name(engine) -> None:
    error = _raised(
        engine,
        "INSERT INTO made_up (phone, code) VALUES (:p, NULL)",
        IntegrityError,
        p="+canary",
    )
    assert "canary" not in _everything(error)
    assert '"code"' in str(error)


@pytest.mark.parametrize(
    "kind_of, value",
    [
        ("integer", "canary-number"),
        ("integer", 'can"canary"ary'),  # a quote inside the quoted value
        ("integer", 'first"\ncanary'),
        ("date", "2026-13-45 canary"),
        ("date", "2026-13-45"),
        ("integer", "99999999999999"),
        ("uuid", "canary-uuid"),
        ("boolean", "canary-bool"),
    ],
)
def test_a_quoted_value_in_the_primary_message(engine, kind_of, value) -> None:
    error = _raised(
        engine,
        f"SELECT CAST(CAST(:v AS text) AS {kind_of})",
        DataError,
        v=value,
    )
    said = _everything(error)
    assert "canary" not in said and value not in said
    assert error.orig.sqlstate.startswith("22")
    assert str(error.orig).strip()


def test_a_syntax_error_shows_no_quoted_text(engine) -> None:
    # Kept off the raising line: the traceback shows the source of that line.
    given = {"v": "canary-syntax"}
    with engine.connect() as connection, pytest.raises(ProgrammingError) as caught:
        connection.exec_driver_sql("SELECT 1 FROM %(v)s", given)
    assert caught.value.orig.sqlstate == "42601"
    assert "canary" not in _everything(caught.value)


def test_a_missing_relation_keeps_its_name(engine) -> None:
    with engine.connect() as connection, pytest.raises(ProgrammingError) as caught:
        connection.execute(text("SELECT 1 FROM made_up_nowhere"))
    assert '"made_up_nowhere"' in str(caught.value)


def test_of_the_context_only_the_function_and_line(engine) -> None:
    with engine.connect() as connection:
        connection.execute(text(_TABLE))
        connection.execute(
            text(
                "CREATE FUNCTION pg_temp.fill(given text) RETURNS void"
                " LANGUAGE plpgsql AS $$ BEGIN"
                " EXECUTE 'INSERT INTO made_up (phone) VALUES ($1)' USING given;"
                " END $$"
            )
        )
        given = {"p": "canary-fn"}
        with pytest.raises(IntegrityError) as caught:
            connection.execute(text("SELECT pg_temp.fill(:p)"), given)
    said = str(caught.value)
    assert "canary" not in _everything(caught.value)
    assert "PL/pgSQL function" in said and "line 1 at EXECUTE" in said
    assert "SQL statement" not in said


def test_listeners_of_the_engine_see_the_cleaned_text(engine) -> None:
    other = create_engine(URL)
    seen: list[str] = []
    event.listen(
        other,
        "handle_error",
        lambda context: seen.append(
            f"{context.original_exception} {context.sqlalchemy_exception}"
        ),
    )
    _raised(
        other,
        "INSERT INTO made_up (phone) VALUES (:p)",
        IntegrityError,
        p="canary-listener",
    )
    other.dispose()
    assert seen and "canary" not in seen[0]


def test_an_async_engine(engine) -> None:
    async def run() -> IntegrityError:
        made = create_async_engine(URL)
        try:
            async with made.connect() as connection:
                await connection.execute(text(_TABLE))
                with pytest.raises(IntegrityError) as caught:
                    await connection.execute(
                        text("INSERT INTO made_up (phone) VALUES (:p)"),
                        {"p": "canary-async"},
                    )
            return caught.value
        finally:
            await made.dispose()

    error = asyncio.run(run())
    assert "canary" not in _everything(error)
    assert "ck_made_up_phone" in str(error)


def test_a_direct_driver_error_is_cleaned_where_caught(engine) -> None:
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute(_TABLE)
        given = ("canary",)
        with pytest.raises(CheckViolation, match="ck_made_up_phone") as caught:
            cursor.execute("INSERT INTO made_up (phone) VALUES (%s)", given)
    finally:
        raw.close()
    cleaned = clean_database_error(caught.value)
    said = "".join(traceback.format_exception(cleaned))
    assert cleaned is caught.value
    assert "canary" not in said and "ck_made_up_phone" in said


# An error the server never answered has no SQLSTATE. The bound values are in
# its text all the same.
_TWO = "INSERT INTO made_up (phone, code) VALUES (:p, :c)"


@pytest.mark.parametrize(
    "values, kind",
    [
        ({"p": "+canary-phone", "c": "nul\x00byte"}, DataError),
        ({"p": "+canary-phone"}, StatementError),
        ({"p": "+canary-phone", "c": object()}, ProgrammingError),
    ],
    ids=["nul-byte", "missing-bind-value", "type-not-adapted"],
)
def test_no_sqlstate_shows_no_bound_value(engine, values, kind) -> None:
    error = _raised(engine, _TWO, kind, **values)
    assert not getattr(error.orig, "sqlstate", None)
    assert "canary" not in _everything(error)
    assert "INSERT INTO made_up" in str(error)


def test_a_lost_connection_shows_no_bound_value(engine) -> None:
    given = {"p": "+canary-phone", "c": "canary-code"}
    other = create_engine(URL)
    with other.connect() as connection:
        connection.execute(text(_TABLE))
        number = connection.connection.dbapi_connection.fileno()
        with socket.socket(fileno=os.dup(number)) as line:
            line.shutdown(socket.SHUT_RDWR)
        with pytest.raises(OperationalError) as caught:
            connection.execute(text(_TWO), given)
    other.dispose()
    assert not caught.value.orig.sqlstate
    assert "canary" not in _everything(caught.value)


def test_an_async_engine_with_a_missing_bind_value(engine) -> None:
    given = {"p": "+canary-async"}

    async def run() -> StatementError:
        made = create_async_engine(URL)
        try:
            async with made.connect() as connection:
                await connection.execute(text(_TABLE))
                with pytest.raises(StatementError) as caught:
                    await connection.execute(text(_TWO), given)
            return caught.value
        finally:
            await made.dispose()

    error = asyncio.run(run())
    assert "canary" not in _everything(error)


_PROCESS = """
    import os, sys
    from sqlalchemy import create_engine, text
    url = os.environ["GIVEN_URL"]
    engine = create_engine(url)  # made before anything is installed
    if sys.argv[1] != "none":
        exec(sys.argv[1])
    with engine.connect() as connection:
        try:
            connection.execute(text("SELECT CAST(CAST(:v AS text) AS integer)"),
                               {"v": "canary-process"})
        except Exception as error:
            print(error)
"""


@pytest.mark.parametrize(
    "installed, kept",
    [
        ("none", True),  # the control: without it the value is in the text
        (
            "from dotmac_kernel.database_errors import"
            " install_database_error_cleaning as i; i()",
            False,
        ),
        (
            "from dotmac_kernel.monitoring.scrub import install_redaction as i; i()",
            False,
        ),
        (
            "from dotmac_kernel.logging import setup_logging; setup_logging()",
            False,
        ),
    ],
    ids=["not-installed", "installed", "redaction", "log-set-up"],
)
def test_a_process_has_it_only_when_it_installs(installed, kept) -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", textwrap.dedent(_PROCESS), installed],
        env={**os.environ, "GIVEN_URL": URL},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "InvalidTextRepresentation" in done.stdout
    assert ("canary" in done.stdout + done.stderr) is kept
