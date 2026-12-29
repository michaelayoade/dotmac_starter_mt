"""A large export from request to download, made by a runner that signs in as
the limited login and holds only the written list (Exports S4)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_durable_timers.jobs import JobCatalogue, arm
from dotmac_durable_timers.runner_rights import held_work, timers_part
from dotmac_kernel.app_factory import create_app
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.runner_rights import (
    check_runner_rights,
    columns_read,
    grant_runner_rights,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_reporting.access import signed_in_viewer
from dotmac_reporting.exports import (
    INLINE_ROWS,
    ExportFormat,
    open_export,
    read_export,
    request_export,
)
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests import export_runner_probe as probe
from tests.test_durable_timers_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    TIMER_VERSIONS,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="needs PostgreSQL"
)

PACKAGES = Path(REPO_ROOT) / "packages"
ROWS = int(INLINE_ROWS.default) + 500
_APP = """
CREATE SCHEMA app_probe;
CREATE TABLE app_probe.orders (
    id text PRIMARY KEY, tenant_id uuid NOT NULL, name text, note text,
    owner_id uuid);
ALTER TABLE app_probe.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_probe.orders FORCE ROW LEVEL SECURITY;
CREATE POLICY orders_tenant ON app_probe.orders
    USING (tenant_id = public.app_current_tenant_id())
    WITH CHECK (tenant_id = public.app_current_tenant_id());
GRANT USAGE ON SCHEMA app_probe TO app_user;
GRANT SELECT, INSERT ON app_probe.orders TO app_user;
"""


def _config(url: str):
    from alembic.config import Config

    versions = " ".join(
        str(PACKAGES / f"dotmac-{name}/src/dotmac_{name}/migrations/versions")
        for name in ("files", "reporting")
    )
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    config.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS} {versions}",
    )
    config.attributes["module_plane_selections"] = tuple(
        ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
        for code in ("durable_timers", "files", "reporting")
    )
    return config


@dataclass
class World:
    urls: dict[str, str]
    admin: object
    web: DatabaseRuntime
    tenant: uuid.UUID
    person: uuid.UUID
    folder: Path
    login: str = ""

    def sql(self, statement: str, **given: object) -> list:
        with self.admin.begin() as connection:  # type: ignore[attr-defined]
            result = connection.execute(text(statement), given)
            return list(result) if result.returns_rows else []

    def request(self) -> uuid.UUID:
        with self.web.tenant_session(self.tenant) as db:
            scope = TenantScope(self.tenant)
            viewer = signed_in_viewer(db, scope, self.person, STAFF)
            assert viewer is not None
            view = request_export(
                db,
                scope=scope,
                viewer=viewer,
                dataset_code="orders.all",
                file_format=ExportFormat.CSV,
                now=datetime.now(UTC),
            )
            db.commit()
            return view.id

    def arm_every_job(self) -> list[str]:
        """Every job of the runner's assembly, due now."""
        registry = create_app(probe.assembly()).state.module_registry
        catalogue = JobCatalogue.from_registry(
            registry, set(), module_planes=probe.assembly().module_planes
        )
        now = datetime.now(UTC)
        for entry in catalogue.entries():
            with self.web.tenant_session(self.tenant) as db:
                arm(db, tenant_id=self.tenant, entry=entry, now=now, due_at=now)
        return [entry.spec.code for entry in catalogue.entries()]

    def state(self, export: uuid.UUID) -> tuple[str, str | None]:
        return self.sql(
            "SELECT state, note FROM mod_reporting.export_records WHERE id = :i",
            i=export,
        )[0]

    def download(self, export: uuid.UUID) -> bytes:
        with self.web.tenant_session(self.tenant) as db:
            scope = TenantScope(self.tenant)
            viewer = signed_in_viewer(db, scope, self.person, STAFF)
            assert viewer is not None
            opened = open_export(
                db,
                scope=scope,
                viewer=viewer,
                export_id=export,
                now=datetime.now(UTC),
            )
            db.commit()
        return read_export(scope=TenantScope(self.tenant), target=opened).content


@pytest.fixture
def world(
    kept_catalogues: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[World]:
    from alembic import command

    base = make_url(os.environ["TEST_DATABASE_URL"])
    name = f"runner_{uuid.uuid4().hex[:10]}"
    urls = {
        role: base.set(username=role, password=role, database=name).render_as_string(
            hide_password=False
        )
        for role in ("app_admin", "app_user", "outbox_dispatcher")
    }
    login = f"rl_{uuid.uuid4().hex[:8]}"
    urls["login"] = base.set(
        username=login, password=login, database=name
    ).render_as_string(hide_password=False)
    urls["superuser"] = base.set(database=name).render_as_string(hide_password=False)
    server = create_engine(base, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {name}")
        connection.exec_driver_sql(f"CREATE ROLE {login} LOGIN PASSWORD '{login}'")
    admin = create_engine(urls["superuser"])
    web = None
    try:
        with admin.begin() as connection:
            for statement in (
                "ALTER SCHEMA public OWNER TO app_admin",
                f"GRANT CREATE ON DATABASE {name} TO app_admin",
                "GRANT USAGE ON SCHEMA public TO app_user",
            ):
                connection.exec_driver_sql(statement)
        monkeypatch.setenv("MIGRATION_DATABASE_URL", urls["app_admin"])
        command.upgrade(_config(urls["app_admin"]), "heads")
        owner = create_engine(urls["app_admin"])
        with owner.begin() as connection:
            for statement in _APP.split(";\n"):
                if statement.strip():
                    connection.exec_driver_sql(statement)
        tenant = uuid.uuid4()
        with Session(admin) as db:
            db.execute(
                text("INSERT INTO tenants (id, slug, name) VALUES (:i, :s, 'Probe')"),
                {"i": tenant, "s": name},
            )
            party = Party(
                tenant_id=tenant, party_type=PartyType.person, display_name="Asker"
            )
            role = Role(tenant_id=tenant, slug="admin", name="Admin")
            manager = Role(tenant_id=tenant, slug="manager", name="Manager")
            db.add_all([party, role, manager])
            db.flush()
            db.add_all(
                [
                    PartyRoleGrant(tenant_id=tenant, party_id=party.id, role_id=r.id)
                    for r in (role, manager)
                ]
            )
            db.execute(
                text(
                    "INSERT INTO app_probe.orders "
                    "SELECT lpad(n::text, 6, '0'), :t, 'order ' || n, 'kept', "
                    "CASE WHEN n % 2 = 0 THEN CAST(:p AS uuid) END "
                    "FROM generate_series(1, :n) n"
                ),
                {"t": tenant, "n": ROWS, "p": party.id},
            )
            db.commit()
            person = party.id
        folder = tmp_path / "files"
        folder.mkdir()
        monkeypatch.setenv(probe.STORAGE, str(folder))
        monkeypatch.setenv(probe.SNAPSHOT_DSN, urls["app_user"])
        monkeypatch.setenv(probe.LOGIN, login)
        create_app(probe.assembly())
        with owner.begin() as connection:
            grant_runner_rights(connection, probe.rights())
        owner.dispose()
        web = DatabaseRuntime.from_urls(database_url=urls["app_user"], pooled=False)
        yield World(urls, admin, web, tenant, person, tmp_path, login)
    finally:
        if web is not None:
            web.engine.dispose()
        admin.dispose()
        with server.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {login}")
        server.dispose()


def _dsn_file(folder: Path, name: str, dsn: str) -> str:
    path = folder / name
    path.write_text(dsn)
    path.chmod(0o400)
    return str(path)


@dataclass
class Runner:
    process: subprocess.Popen
    log: Path

    def output(self) -> str:
        return self.log.read_text(errors="replace")


@pytest.fixture
def start(world: World) -> Iterator[object]:
    started: list[Runner] = []

    def _start(
        login_dsn: str,
        assembly: str = "assembly",
        snapshot_dsn: str | None = None,
        check: bool = False,
    ) -> Runner:
        number = len(started)
        log = world.folder / f"runner-{number}.log"
        environment = dict(
            os.environ, **{probe.SNAPSHOT_DSN: snapshot_dsn or login_dsn}
        )
        with log.open("wb") as out:
            process = subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "dotmac_durable_timers.run",
                    f"--assembly=tests.export_runner_probe:{assembly}",
                    "--source-application=probe",
                    "--database-dsn-file",
                    _dsn_file(world.folder, f"login-{number}", login_dsn),
                    "--dispatcher-dsn-file",
                    _dsn_file(
                        world.folder,
                        f"dispatcher-{number}",
                        world.urls["outbox_dispatcher"],
                    ),
                    "--heartbeat-file",
                    str(world.folder / f"heartbeat-{number}"),
                    "--poll-interval",
                    "0.2",
                    "--reconcile-interval",
                    "5",
                    *(["--check"] if check else []),
                ],
                cwd=REPO_ROOT,
                env=environment,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        made = Runner(process, log)
        started.append(made)
        return made

    yield _start
    for runner in started:
        if runner.process.poll() is None:
            runner.process.send_signal(signal.SIGTERM)
            try:
                runner.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(runner.process.pid, signal.SIGKILL)
                runner.process.wait(timeout=10)


def _wait(world: World, export: uuid.UUID, runner: Runner) -> tuple[str, str | None]:
    deadline = time.monotonic() + 90
    while True:
        state, note = world.state(export)
        if state not in ("waiting", "queued"):
            return state, note
        assert runner.process.poll() is None, runner.output()[-4000:]
        assert time.monotonic() < deadline, runner.output()[-4000:]
        time.sleep(0.5)


def _outcomes(world: World, runner: Runner, wanted: dict[str, str]) -> None:
    """Wait until each job's last run says what is wanted."""
    deadline = time.monotonic() + 90
    while True:
        rows = world.sql(
            "SELECT job_code, last_outcome, last_detail FROM mod_timers.job_states"
        )
        found = {code: f"{outcome}: {detail}" for code, outcome, detail in rows}
        if all(found.get(code, "").startswith(want) for code, want in wanted.items()):
            return
        assert runner.process.poll() is None, runner.output()[-4000:]
        assert time.monotonic() < deadline, (found, runner.output()[-4000:])
        time.sleep(0.5)


def _files(world: World) -> list:
    return world.sql("SELECT use_code, state FROM mod_files.stored_files ORDER BY 1, 2")


def test_the_runner_makes_the_export_and_runs_its_jobs_as_the_login(
    world: World, start
) -> None:
    login = create_engine(world.urls["login"])
    with login.connect() as connection:
        assert check_runner_rights(connection, probe.rights()) == []
    login.dispose()
    export = world.request()
    runner = start(world.urls["login"])
    assert _wait(world, export, runner) == ("ready", None), runner.output()[-4000:]
    lines = world.download(export).decode("utf-8-sig").splitlines()
    assert len(lines) == ROWS + 1
    # Work for the jobs: an expired export; a view of a person who has no
    # account, which stays.
    world.sql(
        "UPDATE mod_reporting.export_records SET expires_at = now() - interval '1 h'"
    )
    world.sql(
        "INSERT INTO mod_reporting.saved_views "
        "(id, tenant_id, owner_id, name, shared, shape, created_at, updated_at) "
        "VALUES (gen_random_uuid(), :t, gen_random_uuid(), 'left', false, '{}', "
        "now(), now())",
        t=world.tenant,
    )
    world.arm_every_job()
    _outcomes(
        world,
        runner,
        {
            "export_expiry": "ok: expired 1",
            "view_cleanup": "ok: expired 0",
            "timer_history_purge": "ok",
            "published_outbox_purge": "ok",
            "finished_run_purge": "ok",
        },
    )
    world.arm_every_job()
    _outcomes(world, runner, {"file_cleanup": "ok: marked 0, purged 1, failed 0"})
    assert _files(world) == [("reporting.export", "purged")]


def _refused_after(world: World, start, change: str) -> str:
    """Ask, change something, then let the runner make it: the note."""
    export = world.request()
    world.sql(change, p=world.person)
    runner = start(world.urls["login"])
    state, note = _wait(world, export, runner)
    assert state == "failed", runner.output()[-4000:]
    assert _files(world) == []
    return note or ""


@pytest.mark.parametrize(
    "change",
    [
        # The rights to read and export are taken away.
        "DELETE FROM party_role_grants WHERE party_id = :p",
        # The account is switched off.
        "UPDATE parties SET is_active = false WHERE id = :p",
    ],
    ids=["role_taken_away", "account_switched_off"],
)
def test_the_runner_reads_the_persons_rights_again(
    world: World, start, change: str
) -> None:
    assert _refused_after(world, start, change)


def test_sees_all_reduced_to_own_gives_own_rows_only(world: World, start) -> None:
    export = world.request()
    world.sql(
        "DELETE FROM party_role_grants g USING roles r WHERE r.id = g.role_id "
        "AND r.slug = 'manager' AND g.party_id = :p",
        p=world.person,
    )
    runner = start(world.urls["login"])
    assert _wait(world, export, runner) == ("ready", None), runner.output()[-4000:]
    lines = world.download(export).decode("utf-8-sig").splitlines()
    assert len(lines) == ROWS // 2 + 1


def _refused_start(runner: Runner) -> str:
    assert runner.process.wait(timeout=60) == 2, runner.output()[-4000:]
    return runner.output()


def test_a_snapshot_signed_in_as_another_login_keeps_the_runner_off(
    world: World, start
) -> None:
    export = world.request()
    runner = start(world.urls["login"], snapshot_dsn=world.urls["app_user"])
    assert "the export snapshot signs in as app_user" in _refused_start(runner)
    assert world.state(export)[0] not in ("ready", "failed")


def test_one_right_too_many_keeps_the_runner_off_and_names_it(
    world: World, start
) -> None:
    export = world.request()
    world.sql(f"GRANT SELECT (note) ON app_probe.orders TO {world.login}")
    runner = start(world.urls["login"])
    assert "extra: SELECT on app_probe.orders.note" in _refused_start(runner)
    assert world.state(export)[0] not in ("ready", "failed")


def test_a_row_rule_for_the_web_login_only_is_named(world: World, start) -> None:
    """The login would read no row and write an empty file without a word."""
    world.sql("ALTER POLICY orders_tenant ON app_probe.orders TO app_user")
    runner = start(world.urls["login"])
    assert "a row rule of app_probe.orders" in _refused_start(runner)


def test_as_the_login_no_other_rows_of_the_shared_tables_are_touched(
    world: World,
) -> None:
    export = world.request()
    world.sql(
        "INSERT INTO mod_files.stored_files (id, tenant_id, use_code, provider_code, "
        "storage_key, original_filename, size_bytes, declared_media_type, "
        "detected_media_type, checksum_sha256, state) "
        "VALUES (gen_random_uuid(), :t, 'imports.upload', 'local_disk', 'k', "
        "'a.csv', 1, 'text/csv', 'text/csv', 'sha256:' || repeat('a', 64), "
        "'available')",
        t=world.tenant,
    )
    login = create_engine(world.urls["login"])

    def run(statement: str) -> int:
        with login.begin() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(world.tenant)},
            )
            return connection.execute(text(statement)).rowcount

    # A task of another module, then an event of another module.
    for table, columns, values in (
        (
            "mod_timers.task_runs",
            "(id, tenant_id, kind, module_code, task_code, lane, args, status, "
            "queued_at, due_at)",
            "(gen_random_uuid(), public.app_current_tenant_id(), 'task', 'files', "
            "'export', 'reports', '{}', 'queued', now(), now())",
        ),
        (
            "public.outbox_events",
            "(id, tenant_id, event_type, payload, status, available_at, "
            "created_at, attempts)",
            "(gen_random_uuid(), public.app_current_tenant_id(), 'billing.x.v1', "
            "'{}', 'pending', now(), now(), 0)",
        ),
    ):
        with pytest.raises(DBAPIError, match="row-level security"):
            run(f"INSERT INTO {table} {columns} VALUES {values}")  # noqa: S608
    other = "WHERE use_code = 'imports.upload'"
    assert run(f"SELECT 1 FROM mod_files.stored_files {other}") == 0  # noqa: S608
    assert run(f"UPDATE mod_files.stored_files SET state = 'deleted' {other}") == 0  # noqa: S608
    with pytest.raises(DBAPIError, match="permission denied"):
        run(f"DELETE FROM mod_files.stored_files {other}")  # noqa: S608
    login.dispose()
    assert world.state(export)


def test_the_history_purge_function_is_listed_only_for_a_runner_that_holds_it() -> None:
    held = held_work(probe._spec())
    purge = ("durable_timers", "timer_history_purge")
    assert purge in held.jobs
    without = replace(held, jobs=held.jobs - {purge})
    for work, listed in ((held, True), (without, False)):
        named = [pin.signature for pin in timers_part(work).pins]
        assert any("purge_timer_history" in name for name in named) is listed


def test_every_column_listed_for_the_app_is_read_and_every_read_one_listed() -> None:
    statements: list = []

    class Recorder:
        def scalar(self, statement):
            statements.append(statement)
            return 0

        def execute(self, statement):
            statements.append(statement)
            return self

        def mappings(self):
            return self

        def all(self):
            return []

    reader = probe.Orders()
    for holds in (True, False):
        query = DatasetQuery(
            Viewer(uuid.uuid4(), lambda _code, h=holds: h, STAFF),
            ("name",),
            {},
            "1",
            10,
        )
        reader.count(Recorder(), TenantScope(uuid.uuid4()), query)  # type: ignore[arg-type]
        reader.page(Recorder(), TenantScope(uuid.uuid4()), query)  # type: ignore[arg-type]
    (right,) = probe.APP_PART.tables
    assert columns_read(statements) == {(right.table, c) for c in right.columns}


def test_the_check_option_answers_for_the_deploy(world: World, start) -> None:
    runner = start(world.urls["login"], check=True)
    assert runner.process.wait(timeout=60) == 0, runner.output()[-4000:]
    assert "the runner may start" in runner.output()
