# ruff: noqa: S608 -- fixed made-up table names
"""A made-up module (never shipped) with a status, open money, jobs and a block
on another kind: refused while anything is open, in any organisation; off and on
again with nothing lost; counted by a login that can only count."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID, uuid4

import psycopg
import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import Record, forget, kind, moved_by_facts
from dotmac_kernel.migrations.start_check import start_refusal
from dotmac_kernel.removal import (
    Part,
    RemovalRefused,
    close,
    install_sql,
    running_part,
    server_refusal,
    take_off,
    turn_on,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.pool import NullPool

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from tests.owner_scratch import owner_scratch_database

SCHEMA = "mod_probe_hire"
MODULE = "probe_hire"


class Hire(Record):
    __tablename__ = "hires"
    __table_args__: ClassVar = {"schema": SCHEMA}
    __kind__ = kind(
        "probe_hire",
        "Hire",
        read="probe_hire.read",
        change="probe_hire.change",
        lifecycle=moved_by_facts(
            "status",
            "follows the made-up hiring facts",
            start="waiting",
            running=("waiting", "open"),
            moves={"waiting": ("open", "done"), "open": ("done",)},
            movers={
                "open": ("probe_hire.facts:open",),
                "done": ("probe_hire.facts:end",),
            },
        ),
        sees="everyone_with_the_right",
    )
    status: Mapped[str] = mapped_column(sa.Text)


PARTS = (
    running_part(Hire),
    Part(
        "probe_hire",
        "money still open",
        f"SELECT id FROM {SCHEMA}.hires WHERE owed <> 0",
    ),
    Part(
        "probe_hire_job",
        "waiting job",
        f"SELECT id FROM {SCHEMA}.jobs WHERE done_at IS NULL",
    ),
)

_TENANT_RULES = """
ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {t} FORCE ROW LEVEL SECURITY;
CREATE POLICY isolation ON {t} USING (tenant_id = public.app_current_tenant_id())
    WITH CHECK (tenant_id = public.app_current_tenant_id());
GRANT SELECT, INSERT, UPDATE ON {t} TO app_user
"""


def _migration(counter: str) -> list[str]:
    hires, jobs = f"{SCHEMA}.hires", f"{SCHEMA}.jobs"
    marks = f"{SCHEMA}.place_marks"
    return [
        f"CREATE SCHEMA {SCHEMA}",
        f"GRANT USAGE ON SCHEMA {SCHEMA} TO app_user",
        f"CREATE TABLE {hires} (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
        "status text NOT NULL, owed numeric(20, 6) NOT NULL DEFAULT 0, "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "updated_at timestamptz NOT NULL DEFAULT now())",
        f"CREATE TABLE {jobs} (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
        "done_at timestamptz)",
        # The block on another kind: its own table, one row per place.
        f"CREATE TABLE {marks} (tenant_id uuid NOT NULL, place_id uuid NOT NULL, "
        "mark text NOT NULL, PRIMARY KEY (tenant_id, place_id), "
        "FOREIGN KEY (tenant_id, place_id) "
        "REFERENCES public.places (tenant_id, id))",
        *(_TENANT_RULES.format(t=t) for t in (hires, jobs, marks)),
        *install_sql(
            MODULE,
            SCHEMA,
            parts=PARTS,
            guarded=("hires", "jobs", "place_marks"),
            status=("hires", "status", Hire.__kind__.lifecycle.running),
            counter=counter,
        ),
    ]


@dataclass
class Made:
    url: str
    counter: str
    app: str
    engine: Engine


@pytest.fixture(scope="module")
def made() -> Iterator[Made]:
    name = f"counter_{uuid4().hex[:10]}"
    password = secrets.token_hex(16)
    server = create_engine(
        os.environ["TEST_MIGRATION_DATABASE_URL"], isolation_level="AUTOCOMMIT"
    )
    with server.connect() as conn:
        conn.execute(text(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'"))
    try:
        with owner_scratch_database("removal") as url:
            old = os.environ.get("MIGRATION_DATABASE_URL")
            os.environ["MIGRATION_DATABASE_URL"] = url
            try:
                config = Config("alembic.ini")
                config.set_main_option(
                    "version_locations",
                    "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
                )
                command.upgrade(config, "heads")
            finally:
                if old is None:
                    del os.environ["MIGRATION_DATABASE_URL"]
                else:
                    os.environ["MIGRATION_DATABASE_URL"] = old
            engine = create_engine(url, poolclass=NullPool)  # nothing lingers
            with engine.begin() as conn:
                for statement in _migration(name):
                    conn.execute(text(statement))
            counter = sa.make_url(url).set(username=name, password=password)
            app = sa.make_url(url).set(username="app_user", password=None)
            yield Made(
                url,
                counter.render_as_string(hide_password=False),
                app.render_as_string(hide_password=False),
                engine,
            )
            engine.dispose()
    finally:
        with server.connect() as conn:
            conn.execute(text(f"DROP ROLE {name}"))
        server.dispose()
        forget(Hire)


def _run(made: Made, sql: str, *params: object) -> None:
    """Past the history guard, as any other program of the database would."""
    raw = made.engine.raw_connection()
    try:
        with raw.cursor() as cursor:
            cursor.execute(sql, params or None)
        raw.commit()
    finally:
        raw.close()


def _plain(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://")


@pytest.fixture
def clean(made: Made) -> Iterator[Made]:
    yield made
    for table in ("hires", "jobs", "place_marks"):
        _run(made, f"DELETE FROM {SCHEMA}.{table}")
    _run(made, "UPDATE public.module_states SET state = 'on'")


def _hire(made: Made, status: str = "open", owed: int = 0) -> UUID:
    ident = uuid4()
    _run(
        made,
        f"INSERT INTO {SCHEMA}.hires (id, tenant_id, status, owed) "
        "VALUES (%s, %s, %s, %s)",
        ident,
        uuid4(),
        status,
        owed,
    )
    return ident


def _job(made: Made) -> UUID:
    ident = uuid4()
    _run(
        made,
        f"INSERT INTO {SCHEMA}.jobs (id, tenant_id) VALUES (%s, %s)",
        ident,
        uuid4(),
    )
    return ident


def _states(made: Made) -> str:
    with made.engine.connect() as conn:
        return conn.execute(
            text("SELECT state FROM public.module_states WHERE module = :m"),
            {"m": MODULE},
        ).scalar_one()


def _everything(made: Made) -> list[list[str]]:
    with made.engine.connect() as conn:
        return [
            sorted(
                str(tuple(row))
                for row in conn.execute(text(f"SELECT * FROM {SCHEMA}.{table}"))
            )
            for table in ("hires", "jobs", "place_marks")
        ]


def test_each_open_thing_keeps_it_on_and_is_named(clean: Made) -> None:
    first, second = _hire(clean), _hire(clean, "waiting")  # two organisations
    debt = _hire(clean, "done", owed=5)
    job = _job(clean)
    found = take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
    assert {(f.kind, f.reason, f.number, f.examples) for f in found} == {
        ("probe_hire", "still running", 2, tuple(sorted(map(str, (first, second))))),
        ("probe_hire", "money still open", 1, (str(debt),)),
        ("probe_hire_job", "waiting job", 1, (str(job),)),
    }
    assert "2 probe_hire (still running), first: " in str(found[0])
    assert _states(clean) == "on"


def test_fact_following_running_rows_refuse_removal(clean: Made) -> None:
    row = _hire(clean)
    assert Hire.__kind__.lifecycle.moves
    assert Hire.__kind__.lifecycle.running == ("waiting", "open")
    found = take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
    assert [(f.kind, f.reason, f.number, f.examples) for f in found] == [
        ("probe_hire", "still running", 1, (str(row),))
    ]
    assert _states(clean) == "on"


def test_without_apply_nothing_changes(clean: Made) -> None:
    assert take_off(clean.url, clean.counter, MODULE) == ()
    assert close(clean.url, MODULE) == "on"
    assert _states(clean) == "on"


def test_closing_takes_no_new_work_and_lets_work_end(clean: Made) -> None:
    open_one, ended = _hire(clean), _hire(clean, "done")
    assert close(clean.url, MODULE, apply=True) == "closing"
    for make in (_hire, _job):
        with pytest.raises(psycopg.Error, match="takes no new work"):
            make(clean)
    reopen = f"UPDATE {SCHEMA}.hires SET status = %s WHERE id = %s"
    with pytest.raises(psycopg.Error, match="takes no new work"):
        _run(clean, reopen, "open", ended)
    _run(clean, reopen, "done", open_one)
    assert take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada") == ()
    assert _states(clean) == "off"


def test_off_and_on_again_loses_nothing(clean: Made) -> None:
    tenant, place = uuid4(), uuid4()
    _hire(clean, "done")
    _run(
        clean,
        "INSERT INTO public.tenants (id, slug, name) VALUES (%s, %s, 'Made-up')",
        tenant,
        f"made-up-{tenant.hex[:8]}",
    )
    _run(
        clean,
        "INSERT INTO public.places (id, tenant_id, name, level) "
        "VALUES (%s, %s, 'Made-up', 'country')",
        place,
        tenant,
    )
    _run(
        clean,
        f"INSERT INTO {SCHEMA}.place_marks VALUES (%s, %s, 'kept')",
        tenant,
        place,
    )
    before = _everything(clean)
    assert take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada") == ()
    with pytest.raises(psycopg.Error, match="takes no new work"):
        _hire(clean)
    with pytest.raises(RemovalRefused, match="already off"):
        take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
    with clean.engine.begin() as conn:  # a later migration leaves it off
        for statement in _migration_again():
            conn.execute(text(statement))
    assert _states(clean) == "off"
    assert _everything(clean) == before
    assert turn_on(clean.url, MODULE, apply=True, by="Ada") == "on"
    _hire(clean)
    assert len(_everything(clean)[0]) == len(before[0]) + 1


def _migration_again() -> list[str]:
    return install_sql(MODULE, SCHEMA, parts=PARTS, guarded=())


def test_a_server_that_misses_a_module_not_marked_off_does_not_start(
    clean: Made,
) -> None:
    def started(loaded: set[str]) -> str:
        with clean.engine.connect() as conn, conn.begin():
            return server_refusal(conn, loaded)

    assert started({MODULE}) == ""
    assert MODULE in started(set())
    close(clean.url, MODULE, apply=True)
    assert MODULE in started(set())
    take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
    assert started(set()) == ""
    with clean.engine.connect() as conn, conn.begin():
        conn.execute(
            text(
                "SELECT pg_catalog.pg_advisory_xact_lock("
                "pg_catalog.hashtext('dotmac:modules'))"
            )
        )
        assert "being changed" in started({MODULE})
        with pytest.raises(RemovalRefused, match="another run"):
            turn_on(clean.url, MODULE, apply=True, by="Ada")


def test_the_start_check_asks(clean: Made) -> None:
    config = Config("alembic.ini")
    config.set_main_option(
        "version_locations",
        "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
    )
    scripts = ScriptDirectory.from_config(config)

    def asked(modules: set[str] | None) -> str:
        return start_refusal(clean.url, scripts, upgrade_command="x", modules=modules)

    assert asked(None) == ""  # unchanged where no module list is given
    assert asked({MODULE}) == ""
    assert MODULE in asked(set())


def test_the_counting_login_can_only_count(clean: Made) -> None:
    _hire(clean)
    with psycopg.connect(_plain(clean.counter), autocommit=True) as conn:
        for sql in (
            f"SELECT * FROM {SCHEMA}.hires",
            f"UPDATE {SCHEMA}.hires SET owed = 0",
            "SELECT * FROM public.module_states",
            "SELECT * FROM public.places",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)
        rows = conn.execute(f"SELECT number FROM {SCHEMA}.still_depends()").fetchall()
        assert rows == [(1,)]
    # an ordinary login may not even ask, and would count one organisation
    with psycopg.connect(_plain(clean.app), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(f"SELECT * FROM {SCHEMA}.still_depends()")


@pytest.mark.parametrize("login", ["owner", "ordinary"])
def test_a_wrong_counting_login_leaves_it_on(clean: Made, login: str) -> None:
    url = clean.url if login == "owner" else clean.app
    close(clean.url, MODULE, apply=True)
    with pytest.raises(RemovalRefused, match="can do more|cannot be counted"):
        take_off(clean.url, url, MODULE, apply=True, by="Ada")
    assert _states(clean) == "on"


def test_a_count_that_cannot_be_taken_leaves_it_on(clean: Made) -> None:
    name = sa.make_url(clean.counter).username
    function = f"{SCHEMA}.still_depends()"
    with clean.engine.begin() as conn:
        conn.execute(text(f"REVOKE EXECUTE ON FUNCTION {function} FROM {name}"))
    try:
        with pytest.raises(RemovalRefused, match="cannot be counted"):
            take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
        assert _states(clean) == "on"
    finally:
        with clean.engine.begin() as conn:
            conn.execute(text(f"GRANT EXECUTE ON FUNCTION {function} TO {name}"))


def test_a_connected_server_leaves_it_on(clean: Made) -> None:
    server = create_engine(clean.app)
    with server.connect() as conn:
        conn.execute(text("SELECT 1"))
        with pytest.raises(RemovalRefused, match="still connected: app_user"):
            take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada")
        assert _states(clean) == "on"
    server.dispose()


def test_a_module_that_says_nothing_cannot_be_taken_off(clean: Made) -> None:
    with pytest.raises(RemovalRefused, match="no way"):
        take_off(clean.url, clean.counter, "other", apply=True, by="Ada")


def test_a_change_needs_the_operators_name_and_is_in_the_history(clean: Made) -> None:
    for blank in ("", "  "):
        with pytest.raises(RemovalRefused, match="who"):
            take_off(clean.url, clean.counter, MODULE, apply=True, by=blank)
    take_off(clean.url, clean.counter, MODULE, apply=True, by="Ada Operator")
    turn_on(clean.url, MODULE, apply=True, by="Bo Operator")
    with clean.engine.connect() as conn:
        lines = conn.execute(
            text(
                "SELECT action, details ->> 'operator' "
                "FROM public.platform_audit_events "
                "WHERE entity_id = :m ORDER BY created_at DESC LIMIT 2"
            ),
            {"m": MODULE},
        ).all()
    assert {tuple(line) for line in lines} == {
        ("kernel.modules.taken_off", "Ada Operator"),
        ("kernel.modules.turned_on", "Bo Operator"),
    }
