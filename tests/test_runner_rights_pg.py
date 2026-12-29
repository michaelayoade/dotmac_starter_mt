"""The written-out rights of a limited login, against a real catalogue.

Each road of the S4 review (L3, L4, L5, L8) is opened once on an otherwise
green database, and the check must name it.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_kernel.runner_rights import (
    Fence,
    FunctionPin,
    FunctionRight,
    RightsPart,
    RunnerRights,
    RunnerRightsError,
    TableRight,
    check_runner_rights,
    columns_read,
    grant_runner_rights,
    revoke_runner_rights,
)
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    make_url,
    select,
    text,
)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="needs PostgreSQL"
)

_SCHEMA = """
CREATE SCHEMA app;
CREATE TABLE app.item (id int primary key, name text, note text, amount int);
CREATE TABLE app.upload (id int primary key, kind varchar(40), name text);
ALTER TABLE app.upload ENABLE ROW LEVEL SECURITY;
CREATE POLICY everyone ON app.upload USING (true) WITH CHECK (true);
INSERT INTO app.upload VALUES (1, 'reporting.export', 'a'), (2, 'imports.upload', 'b');
CREATE TABLE app.other (id int primary key, secret_key text);
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE FUNCTION app.tick(n int) RETURNS int LANGUAGE sql SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp AS 'SELECT n + 1';
REVOKE ALL ON FUNCTION app.tick(int) FROM PUBLIC;
CREATE FUNCTION app.own() RETURNS text LANGUAGE sql AS 'SELECT ''x''';
"""
_PIN_FACTS = """
SELECT pg_get_userbyid(p.proowner), md5(p.prosrc) FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'app' AND p.proname = 'tick'
"""


def _engine(url, **given):
    return create_engine(url, poolclass=NullPool, **given)


class World:
    def __init__(self, base, name: str, login: str) -> None:
        self.base, self.name, self.login = base, name, login
        self.admin_url = base.set(database=name)
        self.login_url = self.admin_url.set(username=login, password=login)

    def sql(self, statement: str, url=None) -> list:
        engine = _engine(url or self.admin_url)
        with engine.begin() as connection:
            result = connection.exec_driver_sql(statement)
            return list(result) if result.returns_rows else []

    def rights(self, **changes) -> RunnerRights:
        owner, body = self.sql(_PIN_FACTS)[0]
        part = RightsPart(
            owner="kernel",
            schemas=("app", "public"),
            tables=(
                TableRight("app.item", ("SELECT",), "read items", ("id", "name")),
                TableRight("app.item", ("UPDATE",), "mark items", ("name",)),
                TableRight(
                    "app.upload",
                    ("SELECT", "INSERT", "UPDATE", "DELETE"),
                    "export files",
                    fence=Fence("kind", ("reporting.export",)),
                ),
            ),
            functions=(FunctionRight("app.own()", "a helper"),),
            pins=(
                FunctionPin(
                    "app.tick(integer)",
                    "the clock",
                    owner=owner,
                    language="sql",
                    settings=("search_path=pg_catalog, pg_temp",),
                    executors=(),
                    body_md5=body,
                ),
            ),
            framework=True,
            **changes,
        )
        return RunnerRights(self.login, (part,))

    def check(self, rights: RunnerRights, url=None) -> list[str]:
        engine = _engine(url or self.login_url)
        with engine.connect() as connection:
            return check_runner_rights(connection, rights)


@pytest.fixture()
def world() -> Iterator[World]:
    base = make_url(os.environ["TEST_DATABASE_URL"])
    name, login = f"rr_{uuid4().hex[:10]}", f"rr_login_{uuid4().hex[:8]}"
    server = _engine(base, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {name}")
        connection.exec_driver_sql(f"CREATE ROLE {login} LOGIN PASSWORD '{login}'")
    made = World(base, name, login)
    try:
        for statement in _SCHEMA.split(";\n"):
            if statement.strip():
                made.sql(statement)
        with _engine(made.admin_url).begin() as connection:
            grant_runner_rights(connection, made.rights())
        yield made
    finally:
        with server.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
            connection.exec_driver_sql(f"DROP ROLE {login}")


def test_exactly_the_list_is_green(world: World) -> None:
    assert world.check(world.rights()) == []


def test_the_session_must_be_the_declared_login(world: World) -> None:
    (found,) = world.check(world.rights(), url=world.admin_url)
    assert found.startswith("extra: signed in as")


def test_the_grant_helper_refuses_a_login_that_already_holds_something(
    world: World,
) -> None:
    with _engine(world.admin_url).connect() as connection:
        with pytest.raises(RunnerRightsError, match="already holds"):
            grant_runner_rights(connection, world.rights())


def test_the_way_back_takes_every_right(world: World) -> None:
    rights = world.rights()
    with _engine(world.admin_url).begin() as connection:
        revoke_runner_rights(connection, rights)
    with _engine(world.admin_url).begin() as connection:
        grant_runner_rights(connection, rights)
    assert world.check(rights) == []


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ("GRANT SELECT ON app.other TO {login}", "SELECT on app.other"),
        ("GRANT SELECT (note) ON app.item TO {login}", "SELECT on app.item.note"),
        ("GRANT SELECT ON app.item TO PUBLIC", "SELECT on the whole of app.item"),
        ("REVOKE SELECT (name) ON app.item FROM {login}", "app.item.name"),
        ("GRANT pg_read_all_data TO {login}", "member of pg_read_all_data"),
        ("ALTER ROLE {login} BYPASSRLS", "BYPASSRLS"),
        ("GRANT CREATE ON SCHEMA public TO PUBLIC", "CREATE on schema public"),
        ("ALTER TABLE app.other OWNER TO {login}", "owns"),
        (
            "CREATE SEQUENCE app.s; GRANT USAGE ON SEQUENCE app.s TO PUBLIC",
            "sequence app.s",
        ),
        (
            "CREATE MATERIALIZED VIEW app.m AS SELECT 1 AS a; "
            "GRANT SELECT ON app.m TO PUBLIC",
            "app.m",
        ),
        (
            "CREATE FOREIGN DATA WRAPPER w; CREATE SERVER s FOREIGN DATA WRAPPER w; "
            "CREATE FOREIGN TABLE app.f (a int) SERVER s; "
            "GRANT SELECT ON app.f TO PUBLIC",
            "app.f",
        ),
        (
            "CREATE TABLE app.p (a int) PARTITION BY LIST (a); "
            "CREATE TABLE app.p1 PARTITION OF app.p FOR VALUES IN (1); "
            "GRANT SELECT ON app.p1 TO PUBLIC",
            "app.p1",
        ),
        (
            "ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO {login}",
            "default right",
        ),
        (
            "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC",
            "default right",
        ),
        (
            # Fires for whoever writes the table: no right to execute is needed.
            "CREATE FUNCTION app.t() RETURNS trigger LANGUAGE plpgsql "
            "SECURITY DEFINER AS 'BEGIN RETURN NEW; END'; "
            "REVOKE ALL ON FUNCTION app.t() FROM PUBLIC; "
            "CREATE TRIGGER sly BEFORE INSERT ON app.upload "
            "FOR EACH ROW EXECUTE FUNCTION app.t()",
            "owner-run trigger sly on app.upload",
        ),
        (
            "CREATE RULE sly AS ON INSERT TO app.upload DO ALSO "
            "DELETE FROM app.other",
            "rewrite rule sly on app.upload",
        ),
        (
            "CREATE FUNCTION app.open() RETURNS int LANGUAGE sql SECURITY DEFINER "
            "AS 'SELECT 1'",
            "owner-run function app.open()",
        ),
        (
            "REVOKE EXECUTE ON FUNCTION app.own() FROM PUBLIC, {login}",
            "EXECUTE on app.own()",
        ),
        ("DROP POLICY {login}_fence ON app.upload", "row fence of app.upload"),
        (
            "ALTER POLICY {login}_fence ON app.upload USING (true)",
            "row fence of app.upload",
        ),
        (
            "ALTER TABLE app.upload DISABLE ROW LEVEL SECURITY",
            "row fence of app.upload",
        ),
        ("GRANT pg_read_server_files TO {login}", "pg_read_server_files"),
    ],
)
def test_one_right_too_many_or_too_few_is_named(
    world: World, change: str, named: str
) -> None:
    # psycopg runs several statements of one string together.
    world.sql(change.format(login=world.login))
    found = world.check(world.rights())
    assert any(named in finding for finding in found), found


def test_a_function_that_runs_as_its_caller_opens_nothing(world: World) -> None:
    world.sql("CREATE FUNCTION app.plain() RETURNS int LANGUAGE sql AS 'SELECT 1'")
    assert world.check(world.rights()) == []


def test_the_fence_keeps_the_login_out_of_other_rows(world: World) -> None:
    def run(statement: str) -> int:
        with _engine(world.login_url).begin() as connection:
            result = connection.exec_driver_sql(statement)
            return result.rowcount

    assert run("SELECT * FROM app.upload") == 1
    assert run("UPDATE app.upload SET name = 'z' WHERE id = 2") == 0
    assert run("DELETE FROM app.upload WHERE id = 2") == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        run("INSERT INTO app.upload VALUES (3, 'imports.upload', 'c')")
    assert run("INSERT INTO app.upload VALUES (3, 'reporting.export', 'c')") == 1


def _tool(world: World, name: str, *arguments: str, stdin: bytes | None = None):
    """pg_dump or psql: a local one, or through ``DOTMAC_TEST_PG_EXEC``."""
    prefix = shlex.split(os.environ.get("DOTMAC_TEST_PG_EXEC", ""))
    if not prefix and not shutil.which(name):
        pytest.skip(f"{name} is not installed")
    environment = dict(
        os.environ,
        PGHOST=world.base.host or "",
        PGPORT=str(world.base.port or 5432),
        PGPASSWORD=world.base.password or "",
    )
    return subprocess.run(  # noqa: S603
        [*prefix, name, "-U", world.base.username, *arguments],
        input=stdin,
        env=environment,
        capture_output=True,
        check=True,
    ).stdout


def test_dump_and_restore_stays_green_and_then_each_change_is_named(
    world: World,
) -> None:
    rights = world.rights()
    copy = f"{world.name}_copy"
    server = _engine(world.base, isolation_level="AUTOCOMMIT")
    dump = _tool(world, "pg_dump", world.name)
    with server.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {copy}")
    restored = World(world.base, copy, world.login)
    try:
        _tool(world, "psql", "-q", "-v", "ON_ERROR_STOP=1", "-d", copy, stdin=dump)
        assert restored.check(rights) == []
        head = (
            "CREATE OR REPLACE FUNCTION app.tick(n int) RETURNS int LANGUAGE sql "
            "SECURITY DEFINER SET search_path = "
        )
        for change, named, undo in (
            (
                head + "pg_catalog, pg_temp AS 'SELECT n + 2'",
                "body of function app.tick(integer)",
                head + "pg_catalog, pg_temp AS 'SELECT n + 1'",
            ),
            (
                "ALTER FUNCTION app.tick(int) SET search_path = app",
                "settings of function app.tick(integer)",
                "ALTER FUNCTION app.tick(int) SET search_path = pg_catalog, pg_temp",
            ),
            (
                "GRANT EXECUTE ON FUNCTION app.tick(int) TO PUBLIC",
                "who may execute it of function app.tick(integer)",
                "REVOKE EXECUTE ON FUNCTION app.tick(int) FROM PUBLIC",
            ),
            (
                "ALTER FUNCTION app.tick(int) OWNER TO app_admin",
                "owner of function app.tick(integer)",
                None,
            ),
        ):
            restored.sql(change)
            found = restored.check(rights)
            assert any(named in finding for finding in found), (named, found)
            if undo:
                restored.sql(undo)
                assert restored.check(rights) == []
    finally:
        with server.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE {copy} WITH (FORCE)")


def test_extensions_are_judged_and_repaired_by_taking_away(world: World) -> None:
    wanted = (
        "postgis",
        "postgis_topology",
        "pg_trgm",
        "btree_gist",
        "pgcrypto",
        "pg_stat_statements",
    )
    there = {r[0] for r in world.sql("SELECT name FROM pg_available_extensions")}
    if not set(wanted) <= there:
        pytest.skip("this server has no PostGIS")
    for name in wanted:
        world.sql(f"CREATE EXTENSION {name}")
    rights = world.rights()
    found = world.check(rights)
    assert any("public.geometry_columns" in finding for finding in found), found
    # The repair of the review: take away from everyone, grant back to the roles
    # that need it; never list.
    for schema in ("public", "topology"):
        for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
            world.sql(f"REVOKE ALL ON ALL {kind} IN SCHEMA {schema} FROM PUBLIC")
    world.sql("REVOKE USAGE ON SCHEMA topology FROM PUBLIC")
    world.sql("GRANT EXECUTE ON FUNCTION app.own() TO PUBLIC")
    assert world.check(rights) == []
    world.sql("GRANT SELECT ON public.geography_columns TO PUBLIC")
    found = world.check(rights)
    assert any("public.geography_columns" in finding for finding in found), found


@pytest.mark.parametrize(
    "right",
    [
        ("public.user_credentials", ("SELECT",), ("id",)),
        ("public.auth_sessions", ("SELECT",), ("id",)),
        ("app.item", ("SELECT",), ("password_hash",)),
        ("app.api_token", ("SELECT",), ("id",)),
        ("public.domain_settings", ("UPDATE",), ("value_text",)),
        ("app.item", ("SELECT",), ()),
    ],
)
def test_a_forbidden_or_unnamed_column_fails_the_declaration(right) -> None:
    table, privileges, columns = right
    with pytest.raises(ValueError, match=table.replace(".", r"\.")):
        RightsPart(owner="app", tables=(TableRight(table, privileges, "x", columns),))


def test_every_column_a_statement_reads_is_found_and_hidden_sql_refused() -> None:
    meta = MetaData()
    head = Table(
        "head",
        meta,
        Column("id", Integer),
        Column("owner", String),
        Column("name", String),
        schema="app",
    )
    line = Table(
        "line",
        meta,
        Column("head_id", Integer),
        Column("amount", Integer),
        Column("at", Integer),
        schema="app",
    )
    other = line.alias("other")
    statement = (
        select(head.c.name)
        .join(other, other.c.head_id == head.c.id)
        .where(head.c.owner == "x")
        .order_by(other.c.at)
    )
    assert columns_read([statement]) == {
        ("app.head", "name"),
        ("app.head", "id"),
        ("app.head", "owner"),
        ("app.line", "head_id"),
        ("app.line", "at"),
    }
    with pytest.raises(ValueError, match="hand-written SQL"):
        columns_read([statement.where(text("amount > 0"))])
