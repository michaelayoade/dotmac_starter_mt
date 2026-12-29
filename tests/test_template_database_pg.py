"""The test kit's template databases, on real PostgreSQL.

Needs `TEST_MIGRATION_DATABASE_URL` of a throwaway server, as a superuser.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from dotmac_kernel.testing import template_database as td
from sqlalchemy.engine import URL, make_url

_URL = os.environ.get("TEST_MIGRATION_DATABASE_URL")
pytestmark = pytest.mark.skipif(not _URL, reason="TEST_MIGRATION_DATABASE_URL not set")

_STATE = """
CREATE SCHEMA s; CREATE TABLE s.t (a int, b int); INSERT INTO s.t VALUES (1, 2);
ALTER TABLE s.t ENABLE ROW LEVEL SECURITY; ALTER TABLE s.t FORCE ROW LEVEL SECURITY;
CREATE POLICY p ON s.t USING (a > 0);
CREATE SEQUENCE s.q; CREATE FUNCTION s.f() RETURNS int LANGUAGE sql AS 'SELECT 1';
REVOKE ALL ON FUNCTION s.f() FROM PUBLIC;
GRANT SELECT ON s.t TO PUBLIC; GRANT UPDATE (b) ON s.t TO PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA s GRANT SELECT ON TABLES TO PUBLIC;
"""


def _sql(url: URL, *statements: str) -> list[tuple]:
    with td._connect(url) as connection:
        rows: list[tuple] = []
        for statement in statements:
            cursor = connection.execute(statement)
            rows = cursor.fetchall() if cursor.description else []
        return rows


def _databases(token: str) -> list[str]:
    rows = _sql(
        make_url(_URL).set(database="postgres"),
        f"SELECT datname FROM pg_database WHERE datname LIKE '%{token}%' ORDER BY 1",  # noqa: S608 - a test token
    )
    return [row[0] for row in rows]


@pytest.fixture
def builds() -> list[str]:
    return []


@pytest.fixture
def token() -> Iterator[str]:
    value = uuid.uuid4().hex[:8]
    yield value
    assert _databases(value) == []


@pytest.fixture
def spec(tmp_path: Path, builds: list[str]) -> td.TemplateSpec:
    (tmp_path / "versions").mkdir()
    (tmp_path / "versions" / "0001.py").write_text(_STATE)

    def build(url: URL, target: str) -> None:
        builds.append(url.database)
        _sql(url, (tmp_path / "versions" / "0001.py").read_text())

    return td.TemplateSpec(build=build, inputs=(tmp_path / "versions",))


def test_built_once_and_every_copy_is_its_own(spec, builds, token) -> None:
    with td.TemplateDatabases(_URL, token) as templates:
        with templates.copy(spec) as first:
            _sql(first, "DELETE FROM s.t")
            with templates.copy(spec) as second:
                assert first.database != second.database
                assert _sql(second, "SELECT a FROM s.t") == [(1,)]
    assert len(builds) == 1


def test_a_changed_input_makes_another_template(spec, builds, token) -> None:
    with td.TemplateDatabases(_URL, token) as templates:
        before = templates.template_name(spec)
        with templates.copy(spec):
            pass
        (spec.inputs[0] / "0002.py").write_text("-- more")
        assert templates.template_name(spec) != before
        with templates.copy(spec):
            pass
    assert len(builds) == 2


def test_the_key_follows_server_owner_and_packages(spec, monkeypatch) -> None:
    key = td.content_key(spec, "160004")
    assert td.content_key(spec, "160004") == key
    assert td.content_key(spec, "170000") != key
    owned = td.TemplateSpec(spec.build, spec.inputs, owner="x")
    earlier = td.TemplateSpec(spec.build, spec.inputs, target="before")
    assert td.content_key(earlier, "160004") != key
    assert td.content_key(owned, "160004") != key
    monkeypatch.setattr(td, "_packages", lambda: ["a==1:0"])
    assert td.content_key(spec, "160004") != key
    with pytest.raises(td.TemplateRefused):
        td.content_key(td.TemplateSpec(spec.build, (Path("/no/such"),)), "1")


def test_each_target_revision_has_its_own_template(spec, token) -> None:
    def build(url: URL, target: str) -> None:
        _sql(url, f"CREATE TABLE at_{target} (a int)")

    with td.TemplateDatabases(_URL, token) as templates:
        for target in ("before", "heads"):
            with templates.copy(td.TemplateSpec(build, spec.inputs, target)) as url:
                rows = _sql(
                    url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )
                assert rows == [(f"at_{target}",)]


def test_a_half_built_template_is_never_used(spec, token) -> None:
    def fails(url: URL, target: str) -> None:
        _sql(url, "CREATE TABLE half (a int)")
        raise RuntimeError("stopped half way")

    broken = td.TemplateSpec(fails, spec.inputs)
    with td.TemplateDatabases(_URL, token) as templates:
        with pytest.raises(RuntimeError, match="half way"):
            with templates.copy(broken):
                pass
        assert _databases(token) == []
        # what a killed build leaves behind is dropped and built again
        name = templates.template_name(spec)
        _sql(make_url(_URL).set(database="postgres"),
             f'CREATE DATABASE "{name}_building"')  # fmt: skip
        with templates.copy(spec) as url:
            assert _sql(url, "SELECT a FROM s.t") == [(1,)]


@pytest.mark.parametrize(
    "statement",
    [
        'GRANT CONNECT ON DATABASE "{db}" TO PUBLIC',
        "ALTER DATABASE \"{db}\" SET work_mem = '8MB'",
    ],
)
def test_rights_and_settings_on_the_database_are_refused(
    spec, token, statement
) -> None:
    def build(url: URL, target: str) -> None:
        _sql(url, statement.format(db=url.database))

    with td.TemplateDatabases(_URL, token) as templates:
        with pytest.raises(td.TemplateRefused, match="on the database itself"):
            with templates.copy(td.TemplateSpec(build, spec.inputs)):
                pass


def test_two_runs_do_not_share_or_drop_each_others(spec, builds) -> None:
    one, two = uuid.uuid4().hex[:8], uuid.uuid4().hex[:8]
    first = td.TemplateDatabases(_URL, one)
    second = td.TemplateDatabases(_URL, two)
    with first.copy(spec), second.copy(spec):
        pass
    first.close()
    assert _databases(one) == []
    assert len(_databases(two)) == 1
    second.close()
    assert _databases(two) == []
    assert len(builds) == 2


def test_workers_of_one_run_build_once_and_the_last_one_drops(
    spec, builds, token
) -> None:
    workers = [td.TemplateDatabases(_URL, token) for _ in range(3)]
    failures: list[BaseException] = []

    def use(worker: td.TemplateDatabases) -> None:
        try:
            with worker.copy(spec) as url:
                _sql(url, "SELECT 1")
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=use, args=(w,)) for w in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert failures == []
    assert len(builds) == 1
    workers[0].close()
    workers[1].close()
    assert len(_databases(token)) == 1
    workers[2].close()


def test_a_copy_has_the_rights_of_a_fresh_build(spec, token) -> None:
    server = make_url(_URL).set(database="postgres")
    fresh = f"tmpl_fresh_{token}x"[:40].replace(token, "f")
    _sql(server, f'CREATE DATABASE "{fresh}"')
    try:
        spec.build(make_url(_URL).set(database=fresh), spec.target)
        expected = td.rights_snapshot(make_url(_URL).set(database=fresh))
        with td.TemplateDatabases(_URL, token) as templates:
            with templates.copy(spec) as url:
                assert td.rights_snapshot(url) == expected
                _sql(url, "GRANT DELETE ON s.t TO PUBLIC")
                changed = td.rights_snapshot(url)
    finally:
        _sql(server, f'DROP DATABASE "{fresh}"')
    assert [k for k in expected if changed[k] != expected[k]] == ["relations"]
    assert expected["policies"] and expected["columns"]
    assert expected["default_privileges"] and expected["functions"]


def test_the_stale_command_drops_only_old_idle_leased_ones(spec, token) -> None:
    server = make_url(_URL).set(database="postgres")
    foreign = f"{td.CLONE_PREFIX}{token}_{'0' * 12}"
    _sql(server, f'CREATE DATABASE "{foreign}"')  # no lease
    templates = td.TemplateDatabases(_URL, token)
    held = templates.copy(spec)
    url = held.__enter__()
    try:

        def said(**more) -> dict[str, str]:
            report = td.drop_stale_databases(_URL, **more)
            return {name: text for name, text in report if token in name}

        assert said(older_than=timedelta(hours=1))[url.database] == "kept: too new"
        report = said(older_than=timedelta(0))
        assert report[url.database] == "would drop"
        assert report[foreign] == "kept: no readable lease"
        with td._connect(url):
            busy = said(older_than=timedelta(0), apply=True)
        assert busy[url.database] == "kept: in use"
        assert foreign in _databases(token)
    finally:
        held.__exit__(None, None, None)
        templates.close()
        _sql(server, f'DROP DATABASE "{foreign}"')
