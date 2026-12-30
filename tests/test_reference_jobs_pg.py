"""The reference application's two daily jobs, run by the real job runner.

A separate process (`python -m dotmac_durable_timers.run`), as a deployment
starts it, on a database migrated from the reference `alembic.ini`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_durable_timers import admin
from dotmac_durable_timers.jobs import JobCatalogue, arm
from dotmac_durable_timers.models import JobState
from dotmac_durable_timers.run import prepare
from dotmac_files import (
    FilePolicy,
    LocalDiskStorageProvider,
    prepare_upload,
    request_deletion,
    stage_file,
)
from dotmac_files.models import TenantStoredFile
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.modules import ModuleRegistry
from dotmac_records import bin as recycle
from dotmac_ticketing import actions
from dotmac_ticketing.actions import CreateTicket
from dotmac_ticketing.contracts import FileRef, TicketActor
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from tests.file_use_support import switch_purge_on
from tests.start_limit import APPLICATION_START_SECONDS
from tests.test_durable_timers_isolation import (
    REPO_ROOT,
    _make_tenant,
    _superuser_url,
    _url_for,
)
from tests.test_records_bin_pg import _tenant_engine

PERSON = uuid.uuid4()
STAFF = TicketActor.staff(PERSON)
DAILY_JOBS = {("records", "bin_remove_due"), ("files", "file_cleanup")}


@pytest.fixture(scope="module")
def database() -> Iterator[dict[str, str]]:
    superuser = _superuser_url()
    name = f"refjobs_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
        from alembic import command
        from alembic.config import Config
        from app.assembly import assembly

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.attributes["module_plane_selections"] = assembly.module_planes
        admin = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(config, "heads")
        with server.connect() as connection:
            for role in ("app_user", "platform_api", "outbox_dispatcher"):
                connection.execute(
                    text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}')
                )
        yield {
            "admin": admin,
            "owner": _url_for(superuser, name),
            "app": _url_for(superuser, name, user="app_user"),
            "dispatcher": _url_for(superuser, name, user="outbox_dispatcher"),
        }
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        server.dispose()


def _catalogue() -> JobCatalogue:
    from app.assembly import assembly

    return JobCatalogue.from_registry(
        ModuleRegistry(assembly.modules), module_planes=assembly.module_planes
    )


def test_both_daily_jobs_are_in_the_reference_catalogue() -> None:
    assert DAILY_JOBS <= {entry.key for entry in _catalogue().entries()}


def _delete_a_ticket_with_a_file(
    db: Session, tenant: uuid.UUID, storage: LocalDiskStorageProvider
) -> tuple[uuid.UUID, uuid.UUID]:
    """A ticket whose stay in the bin ended some time ago."""
    scope = TenantScope(tenant)
    prepared = prepare_upload(
        storage,
        scope=scope,
        policy=FilePolicy(1000, frozenset({".csv"}), frozenset({"text/csv"})),
        original_filename="x.csv",
        declared_media_type="text/csv",
        chunks=[b"a,b\n1,2\n"],
        uploaded_by=PERSON,
    )
    file_id = stage_file(db, prepared=prepared).id
    ticket_id = actions.open_ticket(
        db,
        scope=scope,
        actor=STAFF,
        holds=lambda _: True,
        command=CreateTicket(title="gone"),
        key=uuid.uuid4().hex,
    ).ticket.id
    actions.reply(
        db,
        proof=None,
        scope=scope,
        actor=STAFF,
        holds=lambda _: True,
        ticket_id=ticket_id,
        body="with a file",
        is_internal=False,
        file_refs=[FileRef(file_id)],
        key=uuid.uuid4().hex,
    )
    recycle.delete_record(
        db,
        tenant_id=tenant,
        code="ticketing.ticket",
        record_id=ticket_id,
        actor_id=PERSON,
        now=datetime.now(UTC),
    )
    db.commit()
    return ticket_id, file_id


def _started(runner: subprocess.Popen[bytes], heartbeat: Path, log: Path) -> None:
    """Wait for the runner's first round: a wait for work measures that work."""
    until = time.monotonic() + APPLICATION_START_SECONDS
    while not heartbeat.exists():
        assert runner.poll() is None, log.read_text()[-3000:]
        assert time.monotonic() < until, log.read_text()[-3000:]
        time.sleep(0.2)


def _run_now(
    db: Session,
    tenant: uuid.UUID,
    key: tuple[str, str],
    runner: subprocess.Popen[bytes],
    log: Path,
) -> JobState:
    """Make the job due, then wait for the running process to record it."""
    entry = _catalogue().get(*key)
    assert entry is not None
    now = datetime.now(UTC)
    arm(db, tenant_id=tenant, entry=entry, now=now, due_at=now - timedelta(minutes=1))
    db.commit()
    until = time.monotonic() + 60
    while time.monotonic() < until:
        state = db.scalar(select(JobState).where(JobState.job_code == key[1]))
        if state is not None and state.last_outcome is not None:
            return state
        db.rollback()
        assert runner.poll() is None, "the job runner stopped"
        time.sleep(0.5)
    raise AssertionError(f"{key} did not run: {log.read_text()[-3000:]}")


@contextmanager
def _runner(
    database: dict[str, str], tmp_path: Path, files_dir: Path
) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    """The job runner process, as a deployment starts it."""
    dsn_files = {}
    for role in ("app", "dispatcher"):
        path = tmp_path / f"{role}.dsn"
        path.write_text(database[role])
        path.chmod(0o400)
        dsn_files[role] = str(path)
    log = tmp_path / "runner.log"
    with log.open("w") as output:
        runner = subprocess.Popen(  # noqa: S603 - fixed argv
            [
                sys.executable,
                "-m",
                "dotmac_durable_timers.run",
                "--assembly",
                "tests.reference_jobs_assembly:assembly",
                "--database-dsn-file",
                dsn_files["app"],
                "--dispatcher-dsn-file",
                dsn_files["dispatcher"],
                "--heartbeat-file",
                str(tmp_path / "heartbeat"),
                "--source-application",
                "dotmac_starter_mt",
            ],
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "FILES_STORAGE_DIR": str(files_dir),
                # conftest states it in this process only; unstated is
                # production, where public routes need a trusted proxy.
                "ENVIRONMENT": "test",
            },
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            _started(runner, tmp_path / "heartbeat", log)
            yield runner, log
        finally:
            runner.terminate()
            runner.wait(timeout=30)


def test_the_runner_process_removes_the_ticket_and_then_the_bytes(
    database, tmp_path: Path
) -> None:
    import tests.reference_jobs_assembly  # noqa: F401 - installs the ticket ports
    from app.assembly import assembly

    # This process writes too: install what the runner installs.
    prepare(assembly, source_application="dotmac_starter_mt")
    tenant = _make_tenant(database["admin"])
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    engine = _tenant_engine(database["app"], tenant)
    with Session(engine) as db:
        ticket_id, file_id = _delete_a_ticket_with_a_file(
            db, tenant, LocalDiskStorageProvider(files_dir)
        )
        assert [p for p in files_dir.rglob("*") if p.is_file()]
        switch_purge_on(db, tenant)
        db.commit()
        # The database stamps the dates, so only the owner can make it due.
        owner = create_engine(database["owner"])
        with owner.begin() as connection:
            connection.execute(
                text(
                    "UPDATE mod_records.bin_entries "
                    "SET remove_after = now() - interval '1 second'"
                )
            )
        owner.dispose()
        with _runner(database, tmp_path, files_dir) as (runner, log):
            run = _run_now(db, tenant, ("records", "bin_remove_due"), runner, log)
            assert (run.last_outcome, run.last_detail) == (
                "ok",
                "removed 1, held 0, failed 0, unavailable 0",
            ), log.read_text()[-3000:]
            purge = _run_now(db, tenant, ("files", "file_cleanup"), runner, log)
            assert (purge.last_outcome, purge.last_detail) == (
                "ok",
                "marked 0, purged 1, failed 0; "
                "0 originals still exist (see the audit trail)",
            ), log.read_text()[-3000:]
        db.rollback()
        assert not [p for p in files_dir.rglob("*") if p.is_file()]
        assert db.get(TenantStoredFile, file_id).purged_at is not None
        kept_text = (
            select(func.count())
            .select_from(TenantTicket)
            .where(TenantTicket.id == ticket_id, TenantTicket.title != "")
        )
        assert db.scalar(kept_text) == 0
    engine.dispose()


def test_a_paused_clean_up_deletes_nothing(database, tmp_path: Path) -> None:
    import tests.reference_jobs_assembly  # noqa: F401 - installs the ticket ports
    from app.assembly import assembly

    prepare(assembly, source_application="dotmac_starter_mt")
    tenant = _make_tenant(database["admin"])
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    engine = _tenant_engine(database["app"], tenant)
    entry = _catalogue().get("files", "file_cleanup")
    assert entry is not None
    scope = TenantScope(tenant)
    with Session(engine) as db:
        storage = LocalDiskStorageProvider(files_dir)
        prepared = prepare_upload(
            storage,
            scope=scope,
            policy=FilePolicy(1000, frozenset({".csv"}), frozenset({"text/csv"})),
            original_filename="x.csv",
            declared_media_type="text/csv",
            chunks=[b"a,b\n1,2\n"],
            uploaded_by=PERSON,
        )
        file_id = stage_file(db, prepared=prepared).id
        request_deletion(db, scope=scope, file_id=file_id, now=datetime.now(UTC))
        switch_purge_on(db, tenant)
        assert admin.pause(
            db, tenant_id=tenant, entry=entry, now=datetime.now(UTC), actor="a"
        )
        db.commit()
        with _runner(database, tmp_path, files_dir) as (runner, log):
            run = _run_now(db, tenant, ("files", "file_cleanup"), runner, log)
        assert run.last_outcome == "skipped_paused", log.read_text()[-3000:]
        db.rollback()
        assert [p for p in files_dir.rglob("*") if p.is_file()]
        assert db.get(TenantStoredFile, file_id).purged_at is None
    engine.dispose()
