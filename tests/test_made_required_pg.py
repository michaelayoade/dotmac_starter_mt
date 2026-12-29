"""A field that becomes required: releases 1 to 3 of a made-up module with data,
with and without release 2 in between. No row is lost, filled wrongly or left
empty, and a refusal names the release to stop at."""

# ruff: noqa: S608 -- fixed made-up table names
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from dotmac_kernel.migrations import upgrade_check
from dotmac_kernel.migrations.required import (
    RequiredError,
    make_required,
    required_question,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from tests.owner_scratch import owner_scratch_database

FILL = "upper(left(name, 3))"
TABLE = "public.made_up_crates"

_ENV = """
from alembic import context
from sqlalchemy import create_engine

engine = create_engine(context.config.attributes["url"])
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
"""
_REVISION = """
from alembic import op
from dotmac_kernel.migrations.required import make_required

revision = "{revision}"
down_revision = {down}
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}
"""
_ONE = '''    op.execute("""
        CREATE TABLE public.made_up_crates (
            id uuid PRIMARY KEY, tenant_id uuid NOT NULL, name text NOT NULL);
        ALTER TABLE public.made_up_crates ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.made_up_crates FORCE ROW LEVEL SECURITY;
        CREATE POLICY made_up_crates_tenant_isolation ON public.made_up_crates
            USING (tenant_id::text = current_setting('app.tenant', true));
    """)'''
_TWO = '    op.execute("ALTER TABLE public.made_up_crates ADD COLUMN code text")'
_THREE = """    make_required(
        op.get_bind(), "public.made_up_crates", "code", stop_at="2", fill={fill!r}
    )"""


def _releases(folder: Path, url: str, fill: str) -> Config:
    (folder / "versions").mkdir()
    (folder / "env.py").write_text(_ENV)
    bodies = [_ONE, _TWO, _THREE.format(fill=fill)]
    for number, body in enumerate(bodies, 1):
        down = "None" if number == 1 else repr(f"crate_{number - 1}")
        (folder / "versions" / f"crate_{number}.py").write_text(
            _REVISION.format(revision=f"crate_{number}", down=down, body=body)
        )
    config = Config()
    config.set_main_option("script_location", str(folder))
    config.attributes["url"] = url
    return config


@pytest.fixture
def url() -> Iterator[str]:
    with owner_scratch_database("required") as scratch:
        yield scratch


@pytest.fixture
def engine(url: str) -> Iterator[Engine]:
    made = create_engine(url)
    yield made
    made.dispose()


def _add(conn: Connection, *names: str) -> None:
    for tenant in (uuid4(), uuid4()):
        for name in names:
            conn.execute(
                text(f"INSERT INTO {TABLE} (id, tenant_id, name) VALUES (:i,:t,:n)"),
                {"i": uuid4(), "t": tenant, "n": name},
            )


def _rows(engine: Engine) -> list[tuple]:
    with engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT id, tenant_id, name, to_jsonb(r) ->> 'code' "
                    f"FROM {TABLE} r ORDER BY id"
                )
            )
        ]


def _state(engine: Engine) -> tuple[str, bool | None]:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version"))
        required = conn.execute(
            text(
                "SELECT attnotnull FROM pg_attribute WHERE attname = 'code' "
                f"AND attrelid = '{TABLE}'::regclass"
            )
        ).scalar()
        return version.scalar_one(), required


def _asked(config: Config, url: str) -> str:
    scripts = ScriptDirectory.from_config(config)
    recorded = upgrade_check.recorded_revisions(url)
    assert recorded is not None
    question = required_question("crate-code", "crate_3", TABLE, "code", stop_at="2")
    applied = upgrade_check.applied_revisions(scripts, recorded)
    return upgrade_check.report(upgrade_check.check(url, [question], applied=applied))


@pytest.mark.parametrize("through_two", [True, False], ids=["1-2-3", "1-3"])
def test_the_fill_rule_fills_every_row_of_every_company(
    tmp_path: Path, url: str, engine: Engine, through_two: bool
) -> None:
    config = _releases(tmp_path, url, FILL)
    command.upgrade(config, "crate_1")
    with engine.begin() as conn:
        _add(conn, "apples", "pears")
    own = {}
    if through_two:
        command.upgrade(config, "crate_2")
        with engine.begin() as conn:
            _add(conn, "plums")
            own_id = conn.execute(
                text(
                    f"UPDATE {TABLE} SET code = 'MINE' WHERE id = (SELECT id FROM "
                    f"{TABLE} WHERE name = 'plums' LIMIT 1) RETURNING id"
                )
            ).scalar_one()
            own = {own_id: "MINE"}
    before = _rows(engine)
    command.upgrade(config, "crate_3")
    assert _rows(engine) == [
        (i, t, name, own.get(i, name[:3].upper())) for i, t, name, _ in before
    ]
    assert _state(engine) == ("crate_3", True)


def test_without_a_rule_skipping_two_is_refused_and_names_it(
    tmp_path: Path, url: str, engine: Engine
) -> None:
    config = _releases(tmp_path, url, "")
    command.upgrade(config, "crate_1")
    with engine.begin() as conn:
        _add(conn, "apples")
    before = _rows(engine)
    assert "release 2" in _asked(config, url) and "2 records" in _asked(config, url)
    with pytest.raises(RequiredError, match="release 2"):
        command.upgrade(config, "crate_3")
    assert _rows(engine) == before
    assert _state(engine) == ("crate_1", None)


def test_without_a_rule_release_two_gives_the_values_and_three_follows(
    tmp_path: Path, url: str, engine: Engine
) -> None:
    config = _releases(tmp_path, url, "")
    command.upgrade(config, "crate_1")
    with engine.begin() as conn:
        _add(conn, "apples")
    command.upgrade(config, "crate_2")
    with pytest.raises(RequiredError, match="2 record.*release 2"):
        command.upgrade(config, "crate_3")
    assert _state(engine) == ("crate_2", False)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE {TABLE} SET code = 'given'"))
    before = _rows(engine)
    assert _asked(config, url) == ""
    command.upgrade(config, "crate_3")
    assert _rows(engine) == before
    assert _state(engine) == ("crate_3", True)


def test_a_rule_that_leaves_a_row_empty_is_refused_whole(
    tmp_path: Path, url: str, engine: Engine
) -> None:
    config = _releases(tmp_path, url, "nullif(name, 'bare')")
    command.upgrade(config, "crate_1")
    with engine.begin() as conn:
        _add(conn, "apples", "bare")
    command.upgrade(config, "crate_2")
    before = _rows(engine)
    with pytest.raises(RequiredError, match="release 2"):
        command.upgrade(config, "crate_3")
    assert _rows(engine) == before
    assert _state(engine) == ("crate_2", False)


def test_a_revision_that_makes_a_field_required_needs_its_question(
    tmp_path: Path,
) -> None:
    _releases(tmp_path, "unused", "")
    marks = upgrade_check.refusal_marks(tmp_path / "versions" / "crate_3.py")
    assert marks == {"required field"}


@pytest.mark.parametrize("bad", ["a b", "x;drop table y", "A"])
def test_a_name_that_is_not_one_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="name"):
        make_required(None, "public.ok", bad, stop_at="2")  # type: ignore[arg-type]
