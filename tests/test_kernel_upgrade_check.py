"""The upgrade check against a real PostgreSQL: it reports and changes nothing."""

from __future__ import annotations

import os
import uuid
from dataclasses import replace

import pytest
import sqlalchemy as sa
from dotmac_kernel.migrations.start_check import (
    EXIT_WRONG_REVISIONS,
    run,
    start_refusal,
    starts_a_server,
)
from dotmac_kernel.migrations.upgrade_check import (
    Question,
    check,
    claim_upgrade,
    describe_error,
    failure,
    full_error,
    listing,
    lock_room,
    other_logins,
    recorded_revisions,
    refusal,
    report,
    write_private,
)


@pytest.fixture
def made_up(admin_engine):
    """A table of made-up rows with one repeated number."""
    name = f"upgrade_check_{uuid.uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE TABLE {name} (number text, note text)"))
        connection.execute(
            sa.text(
                f"INSERT INTO {name} VALUES "  # noqa: S608
                "('7', 'kept-private'), ('7', 'b'), ('8', 'c')"
            )
        )
    url = admin_engine.url.render_as_string(hide_password=False)
    yield url, name
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))


def _question(query: str, rule: str = "Q1", **more) -> Question:
    return Question(rule, "rev_new", "made-up question", query, **more)


def _rows(admin_engine, name: str) -> int:
    with admin_engine.connect() as connection:
        return connection.scalar(sa.text(f"SELECT count(*) FROM {name}"))  # noqa: S608


def test_every_finding_of_every_question_is_reported(made_up) -> None:
    url, name = made_up
    repeated = _question(
        f"SELECT number || ' x' || count(*) FROM {name} "  # noqa: S608
        "GROUP BY number HAVING count(*) > 1"
    )
    held = f"SELECT number FROM {name} WHERE number = '8'"  # noqa: S608
    wide = _question(held, "Q2")
    none = _question("SELECT 1 WHERE false", "Q3")
    findings = check(url, [repeated, wide, none])
    assert [(f.rule, f.found) for f in findings] == [("Q1", "7 x2"), ("Q2", "8")]
    assert "Q1 rev_new: made-up question\n  7 x2" in listing(findings)
    assert report(findings) == (
        "Q1 rev_new: made-up question (1 record)\n"
        "Q2 rev_new: made-up question (1 record)"
    )
    assert check(url, [none]) == () and report(()) == ""


def test_a_question_of_an_applied_revision_is_not_asked(made_up) -> None:
    url, _ = made_up
    broken = _question("SELECT 1 FROM no_such_table")
    assert check(url, [broken], applied={"rev_new"}) == ()
    assert len(check(url, [broken], applied={"other"})) == 1


@pytest.mark.parametrize(
    ("query", "said"),
    [
        ("SELECT 1 FROM no_such_table", "UndefinedTable 42P01"),
        ("SELECT note::integer FROM {name}", "InvalidTextRepresentation 22P02"),
        ("SELECT pg_sleep(5)", "QueryCanceled 57014"),
        ("SET application_name = 'x'", "returns no rows"),
    ],
)
def test_a_question_that_fails_is_a_finding(made_up, query, said) -> None:
    url, name = made_up
    findings = check(url, [_question(query.format(name=name), seconds=0.5)])
    assert len(findings) == 1 and said in findings[0].found
    assert "kept-private" not in report(findings)


@pytest.mark.parametrize(
    "query",
    [
        "DELETE FROM {name} RETURNING number",
        "DROP TABLE {name}",
        "SELECT 1; DELETE FROM {name}",
        "COMMIT; BEGIN READ WRITE; DELETE FROM {name}; COMMIT",
        "SELECT set_config('transaction_read_only', 'off', true)",
        "WITH gone AS (DELETE FROM {name} RETURNING 1) SELECT * FROM gone",
        "SELECT nextval('{name}_seq')",
    ],
)
def test_the_session_refuses_every_change(made_up, admin_engine, query) -> None:
    url, name = made_up
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE SEQUENCE {name}_seq"))
    try:
        findings = check(url, [_question(query.format(name=name))])
        assert findings and "could not be answered" in findings[0].found
        assert _rows(admin_engine, name) == 3
    finally:
        with admin_engine.begin() as connection:
            connection.execute(sa.text(f"DROP SEQUENCE {name}_seq"))


def test_no_connection_is_a_finding() -> None:
    url = "postgresql+psycopg://nobody@127.0.0.1:1/none"
    assert "could not be answered" in check(url, [_question("SELECT 1")])[0].found


def test_a_long_answer_is_cut_and_says_so(made_up) -> None:
    url, _ = made_up
    findings = check(url, [_question("SELECT generate_series(1, 500)")])
    assert len(findings) == 101 and "more than 100" in findings[-1].found
    assert report(findings).endswith("(more than 100 records)")


def test_two_questions_of_one_name_are_refused(made_up) -> None:
    url, _ = made_up
    one = _question("SELECT 1")
    with pytest.raises(ValueError, match="same rule"):
        check(url, [one, replace(one, revision="other")])


@pytest.mark.parametrize(
    ("only_if", "found"),
    [
        ("SELECT to_regclass('no_such_table') IS NOT NULL", 0),
        ("SELECT true", 1),
        ("SELECT NULL::boolean", 1),
        ("SELECT 1 FROM no_such_table", 1),
    ],
)
def test_only_a_plain_false_leaves_a_question_out(made_up, only_if, found) -> None:
    url, _ = made_up
    question = _question("SELECT 1 FROM no_such_table", only_if=only_if)
    assert len(check(url, [question])) == found


def test_a_login_that_sees_only_some_rows_is_a_finding(made_up, admin_engine) -> None:
    url, name = made_up
    role = f"{name}_reader"
    with admin_engine.begin() as connection:
        connection.execute(sa.text(f"CREATE ROLE {role} LOGIN PASSWORD '{role}'"))
        connection.execute(sa.text(f"GRANT SELECT ON {name} TO {role}"))
        connection.execute(sa.text(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY"))
    try:
        limited = sa.make_url(url).set(username=role, password=role)
        findings = check(
            limited.render_as_string(hide_password=False),
            [_question(f"SELECT number FROM {name}")],  # noqa: S608
        )
        assert [f.found for f in findings] == [
            "could not be answered: InsufficientPrivilege 42501"
        ]
    finally:
        with admin_engine.begin() as connection:
            connection.execute(sa.text(f"DROP TABLE {name}"))
            connection.execute(sa.text(f"DROP ROLE {role}"))


def test_the_lock_room_is_the_servers_own(admin_engine) -> None:
    url = admin_engine.url.render_as_string(hide_password=False)
    with admin_engine.connect() as connection:
        held = [
            int(connection.exec_driver_sql(f"SHOW {name}").scalar_one())
            for name in ("max_locks_per_transaction", "max_connections")
        ]

    assert lock_room(url) == held[0] * held[1]


def test_no_record_and_no_row_is_in_what_may_be_printed(admin_engine, tmp_path) -> None:
    """A made-up number and a made-up row reach the private file only."""
    name = f"upgrade_check_{uuid.uuid4().hex}"
    number, row = "CUST-0004711", "made-up person of 4 Invented Road"
    with admin_engine.begin() as connection:
        connection.execute(
            sa.text(
                f"CREATE TABLE {name} (number text CONSTRAINT {name}_one UNIQUE, "
                "note text NOT NULL, size int CHECK (size > 0))"
            )
        )
        connection.execute(
            sa.text(f"INSERT INTO {name} VALUES ('{number}', '{row}', 1)")  # noqa: S608
        )
    url = admin_engine.url.render_as_string(hide_password=False)
    engine = sa.create_engine(url, hide_parameters=True)
    try:
        found = check(url, [_question(f"SELECT number FROM {name}")])  # noqa: S608
        printed = [report(found)]
        private = [listing(found)]
        for statement in (
            f"INSERT INTO {name} VALUES ('{number}', '{row}', 1)",  # noqa: S608
            f"INSERT INTO {name} VALUES ('other', '{row}', 0)",  # noqa: S608
        ):
            with pytest.raises(sa.exc.DBAPIError) as raised, engine.begin() as c:
                c.execute(sa.text(statement))
            printed.append(describe_error(raised.value))
            private.append(full_error(raised.value))
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(sa.text(f"DROP TABLE {name}"))

    said = "\n".join(printed)
    assert number not in said and row not in said
    assert f"UniqueViolation code 23505 constraint {name}_one" in said
    path = write_private("\n".join(private), str(tmp_path))
    with open(path, encoding="utf-8") as written:
        content = written.read()
    assert number in content and row in content
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_an_upgrade_waits_for_nobody_and_shares_with_nobody(made_up) -> None:
    url, _ = made_up
    engine = sa.create_engine(url)
    try:
        with engine.connect() as other, engine.connect() as one, one.begin():
            own = str(one.exec_driver_sql("SELECT current_user").scalar_one())
            other.exec_driver_sql("SELECT 1")
            assert own in other_logins(one)
            assert claim_upgrade(one) == f"these logins are still connected: {own}"
            assert claim_upgrade(one, allowed_logins=other_logins(one)) == ""
            with engine.connect() as second, second.begin():
                assert claim_upgrade(second, allowed_logins=[own]) == (
                    "another upgrade of this database is running"
                )
    finally:
        engine.dispose()


def test_the_time_limits_hold_for_the_upgrades_transaction_only(made_up) -> None:
    url, _ = made_up
    engine = sa.create_engine(url)

    def limits(connection) -> list[str]:
        return [
            str(connection.exec_driver_sql(f"SHOW {name}").scalar_one())
            for name in ("lock_timeout", "idle_in_transaction_session_timeout")
        ]

    try:
        with engine.connect() as connection:
            with connection.begin():
                before = limits(connection)
                there = other_logins(connection)
                assert (
                    claim_upgrade(
                        connection,
                        allowed_logins=there,
                        lock_seconds=30,
                        idle_seconds=600,
                    )
                    == ""
                )
                assert limits(connection) == ["30s", "10min"]
            assert limits(connection) == before
    finally:
        engine.dispose()


def test_what_is_printed_names_the_file_that_holds_the_records(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("MIGRATION_REPORT_DIR", str(tmp_path))
    found = check("postgresql+psycopg://n@127.0.0.1:1/n", [_question("SELECT 1")])
    for said, inside in (
        (refusal(found), "made-up question"),
        (failure(ValueError("CUST-0004711")), "CUST-0004711"),
    ):
        assert "CUST-0004711" not in said
        path = said.split(" is in ")[1].split(" on the server")[0]
        assert path.startswith(str(tmp_path))
        with open(path, encoding="utf-8") as written:
            assert inside in written.read()
    monkeypatch.setenv("MIGRATION_REPORT_DIR", str(tmp_path / "none"))
    assert "could not be written" in failure(ValueError("x"))


def _url(admin_engine) -> str:
    return admin_engine.url.render_as_string(hide_password=False)


@pytest.fixture
def versions(admin_engine):
    """A version table of its own, in a database of its own."""
    name = f"revisions_{uuid.uuid4().hex}"
    root = admin_engine.execution_options(isolation_level="AUTOCOMMIT")
    with root.connect() as connection:
        connection.execute(sa.text(f"CREATE DATABASE {name}"))
    url = admin_engine.url.set(database=name).render_as_string(hide_password=False)
    engine = sa.create_engine(url)
    yield url, engine
    engine.dispose()
    with root.connect() as connection:
        connection.execute(sa.text(f"DROP DATABASE {name} WITH (FORCE)"))


def _record(engine, *revisions: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE IF NOT EXISTS alembic_version (version_num text)")
        )
        connection.execute(sa.text("DELETE FROM alembic_version"))
        for revision in revisions:
            connection.execute(
                sa.text("INSERT INTO alembic_version VALUES (:r)"), {"r": revision}
            )


def test_no_reading_beside_an_upgrade_that_has_not_committed(versions) -> None:
    url, engine = versions
    assert recorded_revisions(url) == ()
    _record(engine, "old")
    assert recorded_revisions(url) == ("old",)
    with engine.connect() as upgrade, upgrade.begin():
        assert claim_upgrade(upgrade) == ""
        upgrade.execute(sa.text("UPDATE alembic_version SET version_num = 'new'"))
        assert recorded_revisions(url) is None
    assert recorded_revisions(url) == ("new",)


def test_a_database_that_does_not_answer_reads_as_unknown() -> None:
    assert recorded_revisions("postgresql+psycopg://n@127.0.0.1:1/n") is None


class _Script:
    def __init__(self, revision: str) -> None:
        self.revision = revision


class _Scripts:
    """An image holding the revisions old and new."""

    def get_heads(self):
        return ["new"]

    def walk_revisions(self):
        return [_Script("new"), _Script("old")]

    def iterate_revisions(self, rows, base):
        unknown = set(rows) - {"old", "new"}
        if unknown:
            raise ValueError(unknown)
        return self.walk_revisions() if "new" in rows else [_Script("old")]


@pytest.mark.parametrize(
    ("recorded", "said"),
    [
        (("new",), ""),
        (("old",), "database: old; image: new). Upgrade it with: make upgrade"),
        ((), "database: none; image: new)"),
        (("newer",), "does not hold (database: newer; image: new)"),
    ],
)
def test_only_the_images_own_revisions_may_start(versions, recorded, said) -> None:
    url, engine = versions
    _record(engine, *recorded)
    refused = start_refusal(url, _Scripts(), upgrade_command="make upgrade")
    assert (said in refused) and bool(refused) == bool(said)


def test_the_check_needs_only_a_read(versions) -> None:
    url, engine = versions
    _record(engine, "new")
    login = f"reader_{uuid.uuid4().hex[:12]}"
    with engine.begin() as connection:
        connection.execute(sa.text(f"CREATE ROLE {login} LOGIN PASSWORD 'made-up'"))
        connection.execute(sa.text(f"GRANT SELECT ON alembic_version TO {login}"))
    limited = sa.make_url(url).set(username=login, password="made-up")
    try:
        assert (
            start_refusal(
                limited.set(drivername="postgresql").render_as_string(
                    hide_password=False
                ),
                _Scripts(),
                upgrade_command="x",
            )
            == ""
        )
    finally:
        with engine.begin() as connection:
            connection.execute(sa.text(f"DROP OWNED BY {login}"))
            connection.execute(sa.text(f"DROP ROLE {login}"))


@pytest.mark.parametrize(
    ("command", "server"),
    [
        ("gunicorn -c gunicorn.conf.py app.main:app", True),
        ("/usr/local/bin/uvicorn app.main:app --port 8001", True),
        ("sh -c exec uvicorn app.main:app", True),
        ("celery -A app.celery_app worker --loglevel=info", True),
        ("celery -A app.celery_app beat", True),
        ("python -m app.celery_worker_entrypoint", True),
        ("python -m app.outbox_relay", True),
        ("python -m dotmac_durable_timers.run --assembly app.assembly:assembly", True),
        ("python scripts/migrate.py --check", False),
        ("python -m scripts.migrate", False),
        ("celery -A app.celery_app inspect ping", False),
        ("dotmac-app-key create", False),
    ],
)
def test_which_commands_are_checked(command: str, server: bool) -> None:
    assert starts_a_server(command.split()) is server


def test_a_refused_start_ends_with_its_own_code(versions, capsys) -> None:
    url, engine = versions
    _record(engine, "old")
    started: list[list[str]] = []
    keep = {
        "url": url,
        "load_scripts": _Scripts,
        "upgrade_command": "make upgrade",
        "wait_seconds": 0,
        "execute": lambda program, argv: started.append(argv),
    }
    with pytest.raises(SystemExit) as refused:
        run(["gunicorn", "app.main:app"], **keep)
    assert refused.value.code == EXIT_WRONG_REVISIONS and started == []
    assert "make upgrade" in capsys.readouterr().err
    run(["python", "-m", "scripts.migrate"], **keep)
    _record(engine, "new")
    run(["gunicorn", "app.main:app"], **keep)
    assert [argv[0] for argv in started] == ["python", "gunicorn"]
