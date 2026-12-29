"""Postgres proof for `mod_deploy`: install, upgrade, the database's own rules,
two operators at once, and downgrade.

Provisions its own scratch databases and composes the module's lineage
explicitly, because the reference assembly deliberately does not compose
`dotmac-deployment-control`: a module that decides what a FLEET should run cannot
live inside one of the deployments it decides about (ADR-0057 § 7).

Requires real Postgres (`make test-db-up` / `make test-integration`).
"""

from __future__ import annotations

import base64
import os
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_deployment_control import (
    AssignServerCommand,
    ConfirmServerCommand,
    DeploymentInProgressError,
    DesiredDeployment,
    FinishReport,
    ProposeDeploymentCommand,
    RegisterServerCommand,
    RegisterTargetCommand,
    ReportRefusedError,
    SetDesiredStateCommand,
    StartDeploymentCommand,
    StepReport,
    assign_server,
    confirm_server,
    finish_deployment,
    get_deployment,
    module,
    propose_deployment,
    register_server,
    register_target,
    report_step,
    set_desired_state,
    start_deployment,
)
from dotmac_deployment_control import versions_dir as deploy_versions_dir
from dotmac_deployment_control.models import RETIRED_PLATFORM_TABLES
from dotmac_kernel.audit_actions import (
    AuditActionRegistry,
    AuditActionsNotInstalledError,
    active_audit_actions,
    install_audit_actions,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"

SCHEMA = "mod_deploy"
BEFORE = "dc_0016_controller_key_nonreuse"
NEW_TABLES = ("servers", "deployments", "deployment_steps")
ALL_PRIVILEGES = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
)
IMAGE = "registry.example/app@sha256:" + "1" * 64


@pytest.fixture(autouse=True)
def _audit_actions() -> Iterator[None]:
    try:
        previous = active_audit_actions()
    except AuditActionsNotInstalledError:
        previous = None
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    yield
    if previous is not None:
        install_audit_actions(previous)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — the platform canary needs Postgres")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


class Scratch:
    def __init__(self, superuser: str, name: str) -> None:
        self.superuser = _url_for(superuser, name)
        self.admin = _url_for(superuser, name, user="app_admin")
        self.platform = _url_for(superuser, name, user="platform_api")

    def migrate(self, direction: str, revision: str) -> None:
        from alembic import command
        from alembic.config import Config

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {deploy_versions_dir()}",
        )
        previous = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = self.admin
        try:
            getattr(command, direction)(cfg, revision)
        finally:
            if previous is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = previous

    def rows(self, sql: str, **params: object) -> list[tuple]:
        engine = create_engine(self.superuser)
        try:
            with engine.connect() as conn:
                return [tuple(row) for row in conn.execute(text(sql), params)]
        finally:
            engine.dispose()

    def execute(self, sql: str, *, url: str | None = None, **params: object) -> None:
        engine = create_engine(url or self.superuser)
        try:
            with engine.begin() as conn:
                conn.execute(text(sql), params)
        finally:
            engine.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        """One operator's transaction as the online platform role."""
        engine = create_engine(self.platform)
        session = Session(bind=engine, autoflush=False)
        try:
            yield session
        finally:
            session.close()
            engine.dispose()


@contextmanager
def _scratch() -> Iterator[Scratch]:
    superuser = _superuser_url()
    name = f"deploy_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as conn:
            conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            for role in ("app_user", "platform_api"):
                conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
                conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        setup.dispose()
        yield Scratch(superuser, name)
    finally:
        with server.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        server.dispose()


@pytest.fixture(scope="module")
def installed() -> Iterator[Scratch]:
    """An EMPTY database taken straight to the heads."""
    with _scratch() as scratch:
        scratch.migrate("upgrade", "heads")
        yield scratch


@pytest.fixture
def fresh() -> Iterator[Scratch]:
    with _scratch() as scratch:
        yield scratch


def _cmd() -> str:
    return f"cmd-{uuid.uuid4().hex}"


def _key() -> str:
    return base64.b64encode(uuid.uuid4().bytes * 2).decode()


WHO = {"actor_ref": "person", "second_step_done": True}


def _server(db: Session) -> uuid.UUID:
    server = register_server(
        db, RegisterServerCommand(_cmd(), f"host-{uuid.uuid4().hex[:8]}", **WHO)
    )
    confirm_server(db, ConfirmServerCommand(_cmd(), server.id, _key(), 1, **WHO))
    return server.id


def _environment(db: Session, server_id: uuid.UUID) -> uuid.UUID:
    target = register_target(
        db,
        RegisterTargetCommand(
            _cmd(), f"env-{uuid.uuid4().hex[:8]}", "acme", "erp", "test"
        ),
    )
    target = set_desired_state(
        db,
        SetDesiredStateCommand(
            _cmd(), target.id, DesiredDeployment(release_ref="r", spec={"a": "1"})
        ),
    )
    assign_server(
        db,
        AssignServerCommand(_cmd(), target.id, server_id, target.record_version, **WHO),
    )
    return target.id


def _proposal(db: Session, target_id: uuid.UUID):  # type: ignore[no-untyped-def]
    return propose_deployment(db, ProposeDeploymentCommand(_cmd(), target_id, "report"))


def _start(db: Session, proposal):  # type: ignore[no-untyped-def]
    return start_deployment(
        db,
        StartDeploymentCommand(_cmd(), proposal.id, proposal.record_version, **WHO),
    )


def _insert_deployment(
    scratch: Scratch,
    target_id: uuid.UUID,
    server_id: uuid.UUID,
    *,
    status: str,
    number: int,
) -> None:
    """Raw SQL: what the database refuses with no service in the way."""
    scratch.execute(
        "INSERT INTO mod_deploy.deployments (id, target_id, server_id, operation,"
        " status, order_number, desired_revision, desired_spec, record_version)"
        " VALUES (:id, :t, :s, 'report', :status, :n, 1, '{}', 1)",
        url=scratch.platform,
        id=uuid.uuid4(),
        t=target_id,
        s=server_id,
        status=status,
        n=number,
    )


# ── An empty database ───────────────────────────────────────────────────────


class TestAnEmptyDatabaseInstalls:
    def test_the_catalogue_is_the_live_structure(self, installed: Scratch) -> None:
        """Every declared table, column, position, type and nullability."""
        assert module.database_catalog is not None
        declared = {
            table.name: [
                (c.ordinal, c.name, c.postgres_type.formatted, c.nullable)
                for c in table.columns
            ]
            for table in module.database_catalog.tables
        }
        assert set(declared) == set(module.platform_tables)
        live: dict[str, list[tuple]] = {}
        for table, ordinal, name, formatted, not_null in installed.rows(
            "SELECT c.relname, a.attnum, a.attname,"
            " format_type(a.atttypid, a.atttypmod), a.attnotnull"
            " FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'mod_deploy' AND c.relkind = 'r'"
            " AND a.attnum > 0 AND NOT a.attisdropped"
            " ORDER BY c.relname, a.attnum"
        ):
            live.setdefault(table, []).append((ordinal, name, formatted, not not_null))
        assert live == declared

    @pytest.mark.parametrize("table", NEW_TABLES)
    def test_the_tenant_role_reaches_nothing(
        self, installed: Scratch, table: str
    ) -> None:
        for privilege in ALL_PRIVILEGES:
            ((held,),) = installed.rows(
                "SELECT has_table_privilege('app_user', :t, :p)",
                t=f"{SCHEMA}.{table}",
                p=privilege,
            )
            assert not held, privilege

    @pytest.mark.parametrize("table", NEW_TABLES)
    def test_the_platform_plane_has_no_tenant_scoping_and_cannot_delete(
        self, installed: Scratch, table: str
    ) -> None:
        name = f"{SCHEMA}.{table}"
        ((enabled, forced),) = installed.rows(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class"
            " WHERE oid = CAST(:t AS regclass)",
            t=name,
        )
        assert not enabled and not forced
        assert not installed.rows(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = :s"
            " AND table_name = :t AND column_name = 'tenant_id'",
            s=SCHEMA,
            t=table,
        )
        ((delete, truncate),) = installed.rows(
            "SELECT has_table_privilege('platform_api', :t, 'DELETE'),"
            " has_table_privilege('platform_api', :t, 'TRUNCATE')",
            t=name,
        )
        assert not delete and not truncate

    def test_no_foreign_key_leaves_the_schema(self, installed: Scratch) -> None:
        assert not installed.rows(
            "SELECT conname FROM pg_constraint c"
            " JOIN pg_class t ON t.oid = c.conrelid"
            " JOIN pg_class tt ON tt.oid = c.confrelid"
            " JOIN pg_namespace n ON n.oid = t.relnamespace"
            " JOIN pg_namespace tn ON tn.oid = tt.relnamespace"
            " WHERE c.contype = 'f' AND n.nspname = 'mod_deploy'"
            " AND tn.nspname <> 'mod_deploy'"
        )


# ── The database's own rules ────────────────────────────────────────────────


class TestTheDatabaseHoldsTheRules:
    def test_one_active_deployment_per_environment(self, installed: Scratch) -> None:
        with installed.session() as db:
            server_id = _server(db)
            target_id = _environment(db, server_id)
            db.commit()
        _insert_deployment(
            installed, target_id, server_id, status="running", number=101
        )
        with pytest.raises(DBAPIError, match="uq_deployments_active_target"):
            _insert_deployment(
                installed, target_id, server_id, status="ordered", number=102
            )
        _insert_deployment(
            installed, target_id, server_id, status="failed_unchanged", number=103
        )
        with pytest.raises(DBAPIError, match="uq_deployments_server_order"):
            _insert_deployment(
                installed, target_id, server_id, status="failed_unchanged", number=103
            )

    def test_orders_and_history_cannot_be_rewritten(self, installed: Scratch) -> None:
        with installed.session() as db:
            server_id = _server(db)
            target_id = _environment(db, server_id)
            item = _start(db, _proposal(db, target_id))
            report_step(
                db,
                StepReport(
                    server_id,
                    item.order_number,
                    "check",
                    "done",
                    datetime.now(UTC),
                ),
            )
            db.commit()
        statements = (
            "UPDATE mod_deploy.deployments SET order_number = 999 WHERE id = :d",
            "UPDATE mod_deploy.deployments SET image = 'x' WHERE id = :d",
            "UPDATE mod_deploy.deployments SET desired_spec = '{}' WHERE id = :d",
            "UPDATE mod_deploy.servers SET last_order_number = 0 WHERE id = :s",
            "DELETE FROM mod_deploy.deployments WHERE id = :d",
            "UPDATE mod_deploy.deployment_steps SET state = 'x'"
            " WHERE deployment_id = :d",
            "DELETE FROM mod_deploy.deployment_steps WHERE deployment_id = :d",
        )
        for url in (installed.admin, installed.platform):
            for sql in statements:
                with pytest.raises(DBAPIError):
                    installed.execute(sql, url=url, d=item.id, s=server_id)

    def test_what_is_written_once_stays(self, installed: Scratch) -> None:
        with installed.session() as db:
            server_id = _server(db)
            item = _start(db, _proposal(db, _environment(db, server_id)))
            finish_deployment(
                db,
                FinishReport(
                    server_id,
                    item.order_number,
                    "succeeded",
                    running_image="registry.example/app@sha256:" + "1" * 64,
                ),
            )
            db.commit()
        for sql in (
            "UPDATE mod_deploy.deployments SET not_after = now() WHERE id = :d",
            "UPDATE mod_deploy.deployments SET ordered_at = now() WHERE id = :d",
            "UPDATE mod_deploy.deployments SET running_image = 'x' WHERE id = :d",
            "UPDATE mod_deploy.deployments SET status = 'ordered' WHERE id = :d",
            "UPDATE mod_deploy.servers SET public_key = 'eA==' WHERE id = :s",
            "UPDATE mod_deploy.servers SET key_fingerprint = 'x' WHERE id = :s",
        ):
            with pytest.raises(DBAPIError):
                installed.execute(sql, url=installed.platform, d=item.id, s=server_id)

    def test_a_backup_reference_and_the_closed_answer_are_written_once(
        self, installed: Scratch
    ) -> None:
        with installed.session() as db:
            server_id = _server(db)
            target_id = _environment(db, server_id)
            db.commit()
        _insert_deployment(installed, target_id, server_id, status="running", number=7)
        for first, second in (
            (
                "UPDATE mod_deploy.deployments SET backup_ref = 'b-1'"
                " WHERE server_id = :s AND order_number = 7",
                "UPDATE mod_deploy.deployments SET backup_ref = 'b-2'"
                " WHERE server_id = :s AND order_number = 7",
            ),
            (
                "UPDATE mod_deploy.deployments SET closes_app = true"
                " WHERE server_id = :s AND order_number = 7",
                "UPDATE mod_deploy.deployments SET closes_app = false"
                " WHERE server_id = :s AND order_number = 7",
            ),
        ):
            installed.execute(first, url=installed.platform, s=server_id)
            with pytest.raises(DBAPIError, match="cannot be changed"):
                installed.execute(second, url=installed.platform, s=server_id)

    def test_one_agent_update_per_server_and_only_it_has_no_environment(
        self, installed: Scratch
    ) -> None:
        with installed.session() as db:
            server_id = _server(db)
            db.commit()
        insert = (
            "INSERT INTO mod_deploy.deployments (id, server_id, operation, status,"
            " order_number, desired_revision, desired_spec, record_version)"
            " VALUES (:id, :s, :o, 'running', :n, 0, '{}', 1)"
        )

        def add(operation: str, number: int) -> None:
            installed.execute(
                insert,
                url=installed.platform,
                id=uuid.uuid4(),
                s=server_id,
                o=operation,
                n=number,
            )

        add("update_agent", 1)
        with pytest.raises(DBAPIError, match="uq_deployments_active_agent"):
            add("update_agent", 2)
        with pytest.raises(DBAPIError, match="ck_deployments_target_or_agent"):
            add("report", 3)


# ── Two at once ─────────────────────────────────────────────────────────────


def _while_uncommitted(
    scratch: Scratch,
    first: Callable[[Session], object],
    second: Callable[[Session], object],
) -> tuple[object, object]:
    """Run `second` in its own transaction while `first` is still open, so the
    overlap is forced rather than left to thread timing."""
    outcome: list[object] = []

    def other() -> None:
        with scratch.session() as db:
            try:
                outcome.append(second(db))
                db.commit()
            except Exception as exc:  # handed back to the test
                outcome.append(exc)

    with scratch.session() as db:
        result = first(db)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join(timeout=1.5)
        blocked = thread.is_alive()
        db.commit()
    thread.join(timeout=30)
    assert blocked, f"the second transaction did not wait: {outcome}"
    assert not thread.is_alive()
    return result, outcome[0]


class TestTwoAtOnce:
    def test_two_orders_for_one_environment(self, installed: Scratch) -> None:
        with installed.session() as db:
            server_id = _server(db)
            target_id = _environment(db, server_id)
            one, two = _proposal(db, target_id), _proposal(db, target_id)
            db.commit()
        first, second = _while_uncommitted(
            installed, lambda db: _start(db, one), lambda db: _start(db, two)
        )
        assert isinstance(second, DeploymentInProgressError)
        assert second.deployment_id == first.id  # type: ignore[attr-defined]

    def test_two_orders_for_one_server_get_different_numbers(
        self, installed: Scratch
    ) -> None:
        with installed.session() as db:
            server_id = _server(db)
            one = _proposal(db, _environment(db, server_id))
            two = _proposal(db, _environment(db, server_id))
            db.commit()
        first, second = _while_uncommitted(
            installed, lambda db: _start(db, one), lambda db: _start(db, two)
        )
        assert second.order_number > first.order_number  # type: ignore[attr-defined]

    def test_the_same_report_twice_at_once_is_recorded_once(
        self, installed: Scratch
    ) -> None:
        with installed.session() as db:
            server_id = _server(db)
            item = _start(db, _proposal(db, _environment(db, server_id)))
            db.commit()
        step = StepReport(
            server_id,
            item.order_number,
            "check",
            "done",
            datetime.now(UTC),
        )
        _, second = _while_uncommitted(
            installed,
            lambda db: report_step(db, step),
            lambda db: report_step(db, step),
        )
        assert len(second.steps) == 1  # type: ignore[attr-defined]
        finish = FinishReport(
            server_id, item.order_number, "succeeded", running_image=IMAGE
        )
        first, second = _while_uncommitted(
            installed,
            lambda db: finish_deployment(db, finish),
            lambda db: finish_deployment(db, finish),
        )
        assert second.record_version == first.record_version  # type: ignore[attr-defined]

    def test_a_server_cannot_report_on_another_servers_order(
        self, installed: Scratch
    ) -> None:
        with installed.session() as db:
            mine, theirs = _server(db), _server(db)
            item = _start(db, _proposal(db, _environment(db, mine)))
            db.commit()
            with pytest.raises(ReportRefusedError):
                finish_deployment(
                    db,
                    FinishReport(
                        theirs,
                        item.order_number,
                        "succeeded",
                        running_image=IMAGE,
                    ),
                )
            db.rollback()
            assert get_deployment(db, item.id).status == "ordered"  # type: ignore[union-attr]


# ── Upgrade and downgrade ───────────────────────────────────────────────────

_FILL = {
    "uuid": "gen_random_uuid()",
    "character varying": "'x'",
    "text": "'x'",
    "integer": "1",
    "bigint": "1",
    "boolean": "false",
    "timestamp with time zone": "now()",
    "jsonb": "'{}'",
    "bytea": "'\\x00'::bytea",
}


def _fill_every_old_table(scratch: Scratch) -> tuple[str, ...]:
    """One row in every table `dc_0016` had. Triggers, foreign keys and checks
    are set aside in this throwaway database: the subject is whether rows
    survive the upgrade, not whether these rows are meaningful."""
    tables = ("deployment_targets", *RETIRED_PLATFORM_TABLES)
    engine = create_engine(scratch.superuser)
    try:
        with engine.begin() as conn:
            conn.execute(text("SET session_replication_role = replica"))
            for table in tables:
                for (check,) in conn.execute(
                    text(
                        "SELECT conname FROM pg_constraint WHERE contype = 'c'"
                        " AND conrelid = CAST(:t AS regclass)"
                    ),
                    {"t": f"{SCHEMA}.{table}"},
                ).all():
                    conn.execute(
                        text(f'ALTER TABLE {SCHEMA}.{table} DROP CONSTRAINT "{check}"')
                    )
                columns = conn.execute(
                    text(
                        "SELECT column_name, data_type FROM"
                        " information_schema.columns WHERE table_schema = :s"
                        " AND table_name = :t ORDER BY ordinal_position"
                    ),
                    {"s": SCHEMA, "t": table},
                ).all()
                names = ", ".join(f'"{name}"' for name, _ in columns)
                values = ", ".join(_FILL[kind] for _, kind in columns)
                conn.exec_driver_sql(
                    f"INSERT INTO {SCHEMA}.{table} ({names}) VALUES ({values})"  # noqa: S608
                )
    finally:
        engine.dispose()
    return tables


def _contents(scratch: Scratch, tables: tuple[str, ...]) -> dict[str, list[dict]]:
    return {
        table: [
            row
            for (row,) in scratch.rows(
                f"SELECT to_jsonb(t) FROM {SCHEMA}.{table} t ORDER BY 1"  # noqa: S608
            )
        ]
        for table in tables
    }


class TestUpgradeFromTheSourcesHead:
    def test_no_row_and_no_value_is_lost(self, fresh: Scratch) -> None:
        fresh.migrate("upgrade", BEFORE)
        tables = _fill_every_old_table(fresh)
        assert len(tables) == 22
        before = _contents(fresh, tables)
        assert all(len(rows) == 1 for rows in before.values())

        fresh.migrate("upgrade", "heads")

        after = _contents(fresh, tables)
        (target,) = after["deployment_targets"]
        assert target.pop("server_id") is None
        assert after == before


class TestDowngrade:
    def test_an_unused_revision_comes_off_and_goes_back_on(
        self, fresh: Scratch
    ) -> None:
        fresh.migrate("upgrade", "heads")
        fresh.migrate("downgrade", BEFORE)
        assert fresh.rows("SELECT to_regclass('mod_deploy.servers')") == [(None,)]
        fresh.migrate("upgrade", "heads")
        assert fresh.rows("SELECT to_regclass('mod_deploy.servers')") != [(None,)]

    def test_it_refuses_once_there_is_history(self, fresh: Scratch) -> None:
        fresh.migrate("upgrade", "heads")
        with fresh.session() as db:
            _server(db)
            db.commit()
        with pytest.raises(RuntimeError, match="refuses to discard"):
            fresh.migrate("downgrade", BEFORE)
        ((count,),) = fresh.rows("SELECT count(*) FROM mod_deploy.servers")
        assert count == 1
