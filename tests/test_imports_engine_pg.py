"""The import engine on PostgreSQL, with a made-up kind of data.

The kind is "widgets": each row adds an amount to an account, takes a number
from a `dotmac-numbering` series, writes one item and enqueues one Kernel outbox
event, all through the transaction the engine hands it. Rows are not unique by
reference in the database on purpose: what keeps a record from being made twice
here is the engine.

One section per proof of step 1: migration, declaration, promotion, atomic
refusal, recovery, locks, repeats, cancelling and resume.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dotmac_imports import (
    ATOMIC_MAX_ROWS,
    CancelRefused,
    ColumnMapping,
    FileBeingApplied,
    ImportCaller,
    ImportIssue,
    ImportKind,
    ImportMode,
    ImportRecord,
    ImportRefused,
    ImportRun,
    ImportRunNotFound,
    InvalidRunState,
    KindContext,
    PartitionClaimLost,
    PartitionDescriptor,
    PartitionHeld,
    PartitionPlanInvalid,
    PromotionRefused,
    RowRejected,
    RunStatus,
    RunTakenOver,
    SourceDocument,
    UnknownImportKind,
    apply_atomic,
    apply_claimed_partition,
    apply_next_chunk,
    assign_work,
    claim_partition,
    create_dry_run,
    earlier_imports,
    finalize_partitioned_run,
    get_run,
    get_run_outcomes,
    iter_csv_partitions,
    promote,
    read_claimed_partition,
    register_partition_plan,
    request_cancel,
    run_atomic_apply,
    start_atomic_apply,
    validate_claimed_partition,
    validate_next_chunk,
)
from dotmac_imports.service import _fail_atomic_apply
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_numbering import SeriesConfiguration, allocate, configure_series
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.imports_kit import (
    PRICE_RIGHT,
    RIGHT,
    SEE_ALL_PERMISSION,
    People,
    composed,
    fields,
    make_kind,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
KERNEL_VERSIONS = (
    REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions"
)
ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"
IMPORTS_VERSIONS = (
    REPO_ROOT / "packages/dotmac-imports/src/dotmac_imports/migrations/versions"
)
NUMBERING_VERSIONS = (
    REPO_ROOT / "packages/dotmac-numbering/src/dotmac_numbering/migrations/versions"
)
KIND = "widgets.receipts"
HEADINGS = "Ref No,Amount Paid,note\n"


# ── a database ──────────────────────────────────────────────────────────────


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — these proofs need Postgres")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        host = userhost.rpartition("@")[2]
        scheme_userhost = f"{scheme}://{user}@{host}"
    return f"{scheme_userhost}/{dbname}"


def _upgrade(admin_url: str, imports_versions: Path) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {imports_versions} "
        f"{NUMBERING_VERSIONS}",
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(
            module="numbering",
            planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
        ),
    )
    before = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    try:
        command.upgrade(cfg, "heads")
    finally:
        if before is None:
            del os.environ["MIGRATION_DATABASE_URL"]
        else:
            os.environ["MIGRATION_DATABASE_URL"] = before


_DOMAIN_SQL = (
    "CREATE SCHEMA widgets",
    "CREATE TABLE widgets.accounts (tenant_id uuid NOT NULL, code text NOT NULL, "
    "total integer NOT NULL DEFAULT 0, PRIMARY KEY (tenant_id, code))",
    "CREATE TABLE widgets.items (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
    "tenant_id uuid NOT NULL, reference text NOT NULL, amount integer NOT NULL, "
    "number text NOT NULL)",
    "GRANT USAGE ON SCHEMA widgets TO app_user",
    "GRANT SELECT, INSERT, UPDATE ON widgets.accounts, widgets.items TO app_user",
    "ALTER TABLE widgets.accounts ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE widgets.items ENABLE ROW LEVEL SECURITY",
    "CREATE POLICY t ON widgets.accounts "
    "USING (tenant_id = public.app_current_tenant_id())",
    "CREATE POLICY t ON widgets.items "
    "USING (tenant_id = public.app_current_tenant_id())",
)


@contextmanager
def _scratch() -> Iterator[tuple[str, str]]:
    """An empty database and its (app_admin, app_user) URLs."""
    superuser = _superuser_url()
    name = f"imports_engine_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO platform_api'))
        conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    try:
        yield (
            _url_for(superuser, name, user="app_admin"),
            _url_for(superuser, name, user="app_user"),
        )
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


def _as_superuser(url: str, *statements: str, **values: Any) -> None:
    """Run SQL in one scratch database as the cluster superuser."""
    target = _url_for(_superuser_url(), url.rpartition("/")[2])
    engine = create_engine(target)
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement), values)
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with _scratch() as urls:
        _upgrade(urls[0], IMPORTS_VERSIONS)
        _as_superuser(urls[0], *_DOMAIN_SQL)
        yield urls


# ── one tenant of the made-up application ───────────────────────────────────


class Shop:
    """One tenant: its engine, its people and what its kind has written."""

    def __init__(self, urls: tuple[str, str]) -> None:
        self.tenant_id = uuid.uuid4()
        _as_superuser(
            urls[1],
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:id, :slug, 'Tenant', true)",
            id=self.tenant_id,
            slug=f"t{self.tenant_id.hex[:12]}",
        )
        self.url = urls[1]
        self.engine = create_engine(urls[1], pool_size=10)
        tenant = str(self.tenant_id)

        @event.listens_for(self.engine, "connect")
        def _bind(dbapi_connection, _record):  # type: ignore[no-untyped-def]
            with dbapi_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('app.current_tenant', %s, false)", (tenant,)
                )
            dbapi_connection.commit()

        self.people = People(self.tenant_id)
        self.caller = self.people.add(RIGHT)
        self.scope = TenantScope(tenant_id=self.tenant_id)
        self.written: list[str] = []
        with self.tx() as db:
            configure_series(
                db,
                scope=self.scope,
                configuration=SeriesConfiguration(series_code="widget", prefix="W"),
            )

    @contextmanager
    def tx(self) -> Iterator[Session]:
        """The application's transaction boundary."""
        with Session(self.engine, expire_on_commit=False) as db, db.begin():
            yield db

    def setting(self, key: str, value: int) -> None:
        """An integer setting of the imports module for this tenant."""
        with self.tx() as db:
            db.execute(
                text(
                    "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, "
                    "domain, key, value_type, value_text, is_secret, is_active) "
                    "VALUES (gen_random_uuid(), :t, 'tenant', 'imports', :k, "
                    "'integer', :v, false, true)"
                ),
                {"t": self.tenant_id, "k": key, "v": str(value)},
            )

    def scalar(self, statement: str) -> Any:
        with self.tx() as db:
            return db.execute(text(statement)).scalar_one()

    def effects(self) -> tuple[int, int, int, int, int]:
        """Items, account totals, numbers issued, next number, messages."""
        return (
            self.scalar("SELECT count(*) FROM widgets.items"),
            self.scalar("SELECT coalesce(sum(total), 0) FROM widgets.accounts"),
            self.scalar("SELECT count(*) FROM mod_numbering.allocation_receipts"),
            self.scalar(
                "SELECT coalesce(max(next_value), 0) FROM mod_numbering.series_counters"
            ),
            self.scalar("SELECT count(*) FROM public.outbox_events"),
        )

    def references(self) -> list[str]:
        with self.tx() as db:
            return list(
                db.execute(
                    text("SELECT reference FROM widgets.items ORDER BY reference")
                ).scalars()
            )

    # the made-up kind's writer and duplicate rule
    def write(self, context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        numbers = []
        for row in record.rows:
            db = context.db
            db.execute(
                text(
                    "INSERT INTO widgets.accounts (tenant_id, code, total) VALUES "
                    "(:t, :c, :a) ON CONFLICT (tenant_id, code) DO UPDATE "
                    "SET total = widgets.accounts.total + excluded.total"
                ),
                {"t": context.tenant_id, "c": _account(row), "a": int(row["amount"])},
            )
            number = allocate(
                db,
                scope=self.scope,
                series_code="widget",
                reference_date=date(2026, 1, 15),
                idempotency_key=str(uuid.uuid4()),
            ).formatted_number
            db.execute(
                text(
                    "INSERT INTO widgets.items (tenant_id, reference, amount, number) "
                    "VALUES (:t, :r, :a, :n)"
                ),
                {
                    "t": context.tenant_id,
                    "r": row["reference"],
                    "a": int(row["amount"]),
                    "n": number,
                },
            )
            enqueue_event(
                db,
                tenant_id=context.tenant_id,
                event_type="widgets.received",
                payload={"reference": row["reference"]},
            )
            numbers.append(number)
            self.written.append(row["reference"])
        return {"numbers": numbers}

    def exists(self, context: KindContext, record: ImportRecord) -> bool:
        return bool(
            context.db.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM widgets.items "
                    "WHERE reference = :r)"
                ),
                {"r": record.first["reference"]},
            ).scalar_one()
        )

    def kind(self, **changes: Any) -> ImportKind:
        declared: dict[str, Any] = {"write": self.write, "exists": self.exists}
        declared.update(changes)
        return make_kind(KIND, **declared)

    # steps of one import
    def upload(
        self,
        data: bytes,
        mode: ImportMode = ImportMode.ALL_OR_NOTHING,
        caller: ImportCaller | None = None,
    ) -> tuple[uuid.UUID, SourceDocument]:
        source = SourceDocument(
            file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
        )
        with self.tx() as db:
            run = create_dry_run(
                db,
                caller or self.caller,
                kind=KIND,
                source=source,
                mapping=ColumnMapping(
                    (("amount", "Amount Paid"), ("reference", "Ref No"))
                ),
                mode=mode,
            )
            return run.id, source

    def trial(
        self,
        data: bytes,
        mode: ImportMode = ImportMode.ALL_OR_NOTHING,
        caller: ImportCaller | None = None,
    ) -> tuple[uuid.UUID, SourceDocument]:
        run_id, source = self.upload(data, mode, caller)
        self.check(run_id, data, caller=caller)
        return run_id, source

    def check(
        self, run_id: uuid.UUID, data: bytes, caller: ImportCaller | None = None
    ) -> None:
        while True:
            with self.tx() as db:
                progress = validate_next_chunk(
                    db, caller or self.caller, run_id=run_id, data=data
                )
            if progress.is_complete:
                return

    def promoted(
        self,
        data: bytes,
        mode: ImportMode = ImportMode.ALL_OR_NOTHING,
        caller: ImportCaller | None = None,
    ) -> uuid.UUID:
        run_id, source = self.trial(data, mode, caller)
        with self.tx() as db:
            return promote(
                db, caller or self.caller, run_id=run_id, source=source
            ).run.id

    def atomic(self, run_id: uuid.UUID, data: bytes, **options: Any) -> Any:
        return run_atomic_apply(
            self.tx, self.caller, run_id=run_id, data=data, **options
        )

    def chunk(self, run_id: uuid.UUID, data: bytes, size: int = 200) -> Any:
        with self.tx() as db:
            return apply_next_chunk(
                db, self.caller, run_id=run_id, data=data, chunk_size=size
            )

    def run(self, run_id: uuid.UUID) -> Any:
        with self.tx() as db:
            return get_run(db, self.caller, run_id=run_id)

    def outcomes(self, run_id: uuid.UUID) -> list[tuple[int, str, str | None]]:
        with self.tx() as db:
            return [
                (item.row_number, str(item.status), item.error_code)
                for item in get_run_outcomes(db, self.caller, run_id=run_id)
            ]

    def cancel(self, run_id: uuid.UUID) -> Any:
        with self.tx() as db:
            return request_cancel(db, self.caller, run_id=run_id)


def _account(row: Mapping[str, str]) -> str:
    return f"A{int(row['amount']) % 3}"


@pytest.fixture
def shop(database: tuple[str, str]) -> Iterator[Shop]:
    shop = Shop(database)
    try:
        yield shop
    finally:
        shop.engine.dispose()


def _file(*rows: str) -> bytes:
    return (HEADINGS + "".join(f"{row},\n" for row in rows)).encode()


def _numbered(count: int, prefix: str = "R") -> list[str]:
    return [f"{prefix}-{index:03d},1" for index in range(1, count + 1)]


def _in_thread(action: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    result: dict[str, Any] = {}

    def work() -> None:
        try:
            result["value"] = action()
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, result


def _finish(thread: threading.Thread, result: dict[str, Any]) -> Any:
    thread.join(timeout=120)
    assert not thread.is_alive(), "a worker hung"
    if "error" in result:
        raise result["error"]
    return result.get("value")


class Gate:
    """A writer that stops after its first record until it is let go."""

    def __init__(self, shop: Shop) -> None:
        self.shop = shop
        self.reached = threading.Event()
        self.open = threading.Event()

    def write(self, context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        result = self.shop.write(context, record)
        if not self.reached.is_set():
            self.reached.set()
            assert self.open.wait(timeout=60)
        return result


# ── 1. migration ────────────────────────────────────────────────────────────


def _legacy_data() -> bytes:
    return _file("R-1,1", "R-2,2", "R-3,3", "R-4,4")


class Legacy:
    """Rows in the shape 0.2.0a2 writes under `im_0001` (written as SQL: the
    old code is not installed beside the new)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.tenant_id = uuid.uuid4()
        self.person = uuid.uuid4()
        self.sql(
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:id, :slug, 'Tenant', true)",
            id=self.tenant_id,
            slug=f"l{self.tenant_id.hex[:12]}",
        )

    def sql(self, *statements: str, **values: Any) -> None:
        _as_superuser(self.url, *statements, **values)

    def run(
        self,
        data: bytes,
        *,
        status: str,
        dry_run: bool,
        saved: Sequence[int] = (),
        total: int | None = None,
        source: uuid.UUID | None = None,
        owner: bool = True,
        failed: Sequence[int] = (),
    ) -> uuid.UUID:
        run_id = uuid.uuid4()
        total = len(saved) if total is None else total
        self.sql(
            "INSERT INTO mod_imports.import_runs (id, tenant_id, kind, status, "
            "dry_run, source_run_id, source_file_id, source_checksum_sha256, "
            "source_layout, source_delimiter, source_encoding, column_mapping, "
            "total_rows, ok_rows, failed_rows, created_by) VALUES ("
            ":id, :tenant, :kind, :status, :dry_run, :parent, gen_random_uuid(), "
            ":digest, 'csv', ',', 'utf-8', CAST(:mapping AS json), :total, :ok, "
            ":failed, :created_by)",
            id=run_id,
            tenant=self.tenant_id,
            kind=KIND,
            status=status,
            dry_run=dry_run,
            parent=source,
            digest=hashlib.sha256(data).hexdigest(),
            mapping='[["amount", "Amount Paid"], ["reference", "Ref No"]]',
            total=total,
            ok=total - len(failed),
            failed=len(failed),
            created_by=str(self.person) if owner else None,
        )
        for number in saved:
            self.sql(
                "INSERT INTO mod_imports.import_run_rows (id, tenant_id, run_id, "
                "row_number, row_fingerprint_sha256, status) VALUES "
                "(gen_random_uuid(), :tenant, :run, :number, :print, :status)",
                tenant=self.tenant_id,
                run=run_id,
                number=number,
                print="b" * 64,
                status="error" if number in failed else "ok",
            )
        return run_id

    def items(self, *references: str) -> None:
        for reference in references:
            self.sql(
                "INSERT INTO widgets.items (tenant_id, reference, amount, number) "
                "VALUES (:tenant, :reference, 1, 'OLD')",
                tenant=self.tenant_id,
                reference=reference,
            )

    def partitions(
        self, run_id: uuid.UUID, states: Sequence[str]
    ) -> dict[uuid.UUID, bytes]:
        data = _legacy_data()
        source = SourceDocument(
            file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
        )
        stored = {}
        payloads = iter_csv_partitions(
            source, open_source=lambda: io.BytesIO(data), partition_rows=2
        )
        lines = data.decode().splitlines(keepends=True)
        assert len(lines) == 5
        for payload, state in zip(payloads, states, strict=False):
            file_id = uuid.uuid4()
            stored[file_id] = payload.data
            claimed = state == "claimed"
            self.sql(
                "INSERT INTO mod_imports.import_partitions (id, tenant_id, run_id, "
                "ordinal, start_row, row_count, partition_file_id, "
                "partition_checksum_sha256, byte_size, status, processed_rows, "
                "lease_token, leased_until) VALUES (gen_random_uuid(), :tenant, "
                ":run, :ordinal, :start, :count, :file, :digest, :size, :state, "
                ":processed, :token, :until)",
                tenant=self.tenant_id,
                run=run_id,
                ordinal=payload.ordinal,
                start=payload.start_row,
                count=payload.row_count,
                file=file_id,
                digest=payload.checksum_sha256,
                size=len(payload.data),
                state=state,
                processed=payload.row_count if state == "completed" else 0,
                token=uuid.uuid4() if claimed else None,
                until=datetime.now(UTC) - timedelta(hours=1) if claimed else None,
            )
        return stored


def test_1_a_populated_im_0001_upgrades_without_losing_or_repeating(
    tmp_path: Path,
) -> None:
    old = tmp_path / "im_0001"
    old.mkdir()
    shutil.copy(IMPORTS_VERSIONS / "im_0001_import_runs.py", old)
    data = _legacy_data()
    with _scratch() as urls:
        _upgrade(urls[0], old)
        _as_superuser(urls[0], *_DOMAIN_SQL)
        legacy = Legacy(urls[0])

        trial_done = legacy.run(
            data, status="dry_run_ready", dry_run=True, saved=(1, 2, 3, 4)
        )
        finished = legacy.run(
            data,
            status="completed",
            dry_run=False,
            saved=(1, 2, 3, 4),
            failed=(2,),
            source=trial_done,
        )
        half_trial = legacy.run(data, status="running", dry_run=True, saved=(1, 2))

        def apply_of(**state: Any) -> uuid.UUID:
            parent = legacy.run(
                data, status="dry_run_ready", dry_run=True, saved=(1, 2, 3, 4)
            )
            return legacy.run(data, dry_run=False, source=parent, **state)

        half_real = apply_of(status="running", saved=(1, 2))
        half_refused = apply_of(status="running", saved=(1, 2))
        waiting = apply_of(status="pending")
        orphan_parent = legacy.run(
            data, status="dry_run_ready", dry_run=True, saved=(1,), owner=False
        )
        orphan = legacy.run(
            data,
            status="running",
            dry_run=False,
            saved=(1,),
            source=orphan_parent,
            owner=False,
        )
        parted = apply_of(status="running", saved=(1, 2))
        parted_files = legacy.partitions(parted, ("completed", "claimed"))
        parted_refused = apply_of(status="running", saved=(1, 2))
        refused_files = legacy.partitions(parted_refused, ("completed", "pending"))

        def rows_before_or_after() -> list[Any]:
            target = _url_for(_superuser_url(), urls[0].rpartition("/")[2])
            engine = create_engine(target)
            with engine.connect() as conn:
                found = conn.execute(
                    text(
                        "SELECT id, run_id, row_number, status, "
                        "row_fingerprint_sha256 FROM mod_imports.import_run_rows "
                        "ORDER BY run_id, row_number"
                    )
                ).all()
            engine.dispose()
            return found

        before = rows_before_or_after()
        _upgrade(urls[0], IMPORTS_VERSIONS)
        assert rows_before_or_after() == before

        def state(run_id: uuid.UUID) -> tuple[str, str]:
            target = _url_for(_superuser_url(), urls[0].rpartition("/")[2])
            engine = create_engine(target)
            with engine.connect() as conn:
                found = conn.execute(
                    text(
                        "SELECT status, mode FROM mod_imports.import_runs "
                        "WHERE id = :id"
                    ),
                    {"id": run_id},
                ).one()
            engine.dispose()
            return (found[0], found[1])

        assert state(trial_done) == ("dry_run_ready", "all_or_nothing")
        assert state(finished) == ("completed", "good_rows")
        assert state(half_trial) == ("running", "all_or_nothing")
        assert state(half_real) == ("running", "good_rows")
        assert state(half_refused) == ("running", "good_rows")
        assert state(waiting) == ("pending", "all_or_nothing")
        assert state(parted) == ("running", "good_rows")

        # The application's side, through the new engine.
        shop = Shop.__new__(Shop)
        shop.tenant_id = legacy.tenant_id
        shop.engine = create_engine(urls[1])

        @event.listens_for(shop.engine, "connect")
        def _bind(dbapi_connection, _record):  # type: ignore[no-untyped-def]
            with dbapi_connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('app.current_tenant', %s, false)",
                    (str(legacy.tenant_id),),
                )
            dbapi_connection.commit()

        shop.people = People(legacy.tenant_id)
        shop.people.rights[legacy.person] = {RIGHT, SEE_ALL_PERMISSION}
        shop.caller = shop.people.caller(legacy.person)
        shop.scope = TenantScope(tenant_id=legacy.tenant_id)
        shop.written = []
        with shop.tx() as db:
            configure_series(
                db,
                scope=shop.scope,
                configuration=SeriesConfiguration(series_code="widget", prefix="W"),
            )

        permitted = shop.kind()
        refused = shop.kind(good_rows_permitted=False)

        # A trial stopped part way goes on to the end.
        with composed(permitted):
            shop.check(half_trial, data)
            assert shop.run(half_trial).status == RunStatus.DRY_RUN_READY
            assert [n for n, _, _ in shop.outcomes(half_trial)] == [1, 2, 3, 4]
        assert shop.written == []

        # A real run stopped part way saves only what it had not saved.
        legacy.items("R-1", "R-2")
        with composed(permitted):
            assert shop.chunk(half_real, data).status == RunStatus.COMPLETED
        assert shop.written == ["R-3", "R-4"]

        # The same, for a kind that does not permit it: ended, with the reason.
        with composed(refused):
            assert shop.chunk(half_refused, data).status == RunStatus.FAILED
            ended = shop.run(half_refused)
            assert ended.error_code == "mode_not_permitted"
            assert [n for n, _, _ in shop.outcomes(half_refused)] == [1, 2]
        assert shop.written == ["R-3", "R-4"]

        with composed(refused):
            progress = shop.chunk(orphan, data)
            assert progress.status == RunStatus.FAILED
            assert shop.run(orphan).error_code == "run_has_no_owner"

        # A run that had saved nothing is applied all or nothing (every record
        # is already there by now, so nothing is made again).
        with composed(permitted):
            progress = shop.atomic(waiting, data)
            assert (progress.status, progress.skipped) == (RunStatus.COMPLETED, 4)
        assert shop.written == ["R-3", "R-4"]

        # A run in parts: the finished part stays, the others are claimed again.
        shop.written.clear()
        _as_superuser(urls[0], "DELETE FROM widgets.items")
        legacy.items("R-1", "R-2")
        with composed(permitted):
            while True:
                with shop.tx() as db:
                    claim = claim_partition(db, shop.caller, run_id=parted)
                if claim is None:
                    break
                prepared = read_claimed_partition(
                    claim, open_partition=lambda f: io.BytesIO(parted_files[f])
                )
                with shop.tx() as db:
                    apply_claimed_partition(db, shop.caller, prepared)
            assert shop.run(parted).status == RunStatus.COMPLETED
            assert [n for n, _, _ in shop.outcomes(parted)] == [1, 2, 3, 4]
        assert shop.written == ["R-3", "R-4"]
        assert refused_files

        with composed(refused):
            with shop.tx() as db:
                assert claim_partition(db, shop.caller, run_id=parted_refused) is None
            ended = shop.run(parted_refused)
            assert (ended.status, ended.error_code) == (
                RunStatus.FAILED,
                "parts_not_permitted",
            )
        assert shop.written == ["R-3", "R-4"]

        # Both new terminal states can be stored after the upgrade.
        with composed(permitted):
            unstarted, _ = shop.upload(data)
            assert shop.cancel(unstarted).status == RunStatus.CANCELLED
            mixed = _file("N-1,1", "N-2,x")
            applied = shop.promoted(mixed, ImportMode.GOOD_ROWS)
            assert shop.chunk(applied, mixed).status == RunStatus.COMPLETED_WITH_ERRORS

        # And the mode of a stored run cannot be changed, even by its owner.
        with pytest.raises(DBAPIError, match="mode of an import run is fixed"):
            with shop.tx() as db:
                db.execute(
                    text(
                        "UPDATE mod_imports.import_runs SET mode = 'good_rows' "
                        "WHERE mode = 'all_or_nothing'"
                    )
                )
        shop.engine.dispose()


# ── 2. declaration ──────────────────────────────────────────────────────────


def test_2_kind_tenant_ownership_and_rights_are_checked_everywhere(
    shop: Shop, database: tuple[str, str]
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind(fields=fields(price_right=PRICE_RIGHT))):
        nobody = shop.people.add()
        no_price = shop.caller
        owner = shop.people.add(RIGHT, PRICE_RIGHT)
        other = shop.people.add(RIGHT, PRICE_RIGHT)
        supervisor = shop.people.add(RIGHT, PRICE_RIGHT, SEE_ALL_PERMISSION)
        for denied in (nobody, no_price):
            with pytest.raises(ImportRefused, match="right_missing"):
                shop.upload(data, caller=denied)

        run_id, source = shop.upload(data, caller=owner)
        with shop.tx() as db:
            assert get_run(db, owner, run_id=run_id).mode == ImportMode.ALL_OR_NOTHING
            get_run(db, supervisor, run_id=run_id)

        stranger_shop = Shop(database)
        stranger = stranger_shop.people.add(RIGHT, PRICE_RIGHT, SEE_ALL_PERMISSION)

        def entry_points(caller: ImportCaller) -> list[Callable[[Session], Any]]:
            return [
                lambda db: get_run(db, caller, run_id=run_id),
                lambda db: get_run_outcomes(db, caller, run_id=run_id),
                lambda db: earlier_imports(db, caller, run_id=run_id),
                lambda db: validate_next_chunk(db, caller, run_id=run_id, data=data),
                lambda db: promote(db, caller, run_id=run_id, source=source),
                lambda db: apply_next_chunk(db, caller, run_id=run_id, data=data),
                lambda db: start_atomic_apply(db, caller, run_id=run_id),
                lambda db: apply_atomic(
                    db, caller, run_id=run_id, data=data, token=uuid.uuid4()
                ),
                lambda db: request_cancel(db, caller, run_id=run_id),
                lambda db: assign_work(db, caller, run_id=run_id, work_id=uuid.uuid4()),
                lambda db: claim_partition(db, caller, run_id=run_id),
                lambda db: finalize_partitioned_run(db, caller, run_id=run_id),
                lambda db: register_partition_plan(
                    db,
                    caller,
                    run_id=run_id,
                    source=source,
                    descriptors=(
                        PartitionDescriptor(0, 0, 1, uuid.uuid4(), "a" * 64, 1),
                    ),
                ),
            ]

        for caller in (nobody, no_price, other):
            for index, call in enumerate(entry_points(caller)):
                with pytest.raises(ImportRefused), shop.tx() as db:
                    call(db)
                    raise AssertionError(f"entry point {index} let them in")
        for index, call in enumerate(entry_points(stranger)):
            with pytest.raises(ImportRunNotFound), stranger_shop.tx() as db:
                call(db)
                raise AssertionError(f"entry point {index} crossed tenants")
        stranger_shop.engine.dispose()
        with shop.tx() as db:
            assert get_run(db, owner, run_id=run_id).status == RunStatus.PENDING

        # A worker acting for a supervisor still needs the starter's rights:
        # once they are gone the run is ended, and nothing is checked.
        shop.people.rights[owner.person_id] = set()
        with shop.tx() as db:
            ended = validate_next_chunk(db, supervisor, run_id=run_id, data=data)
        assert (ended.status, ended.processed) == (RunStatus.FAILED, 0)

    with composed(), pytest.raises(UnknownImportKind), shop.tx() as db:
        get_run(db, supervisor, run_id=run_id)


def test_2_a_trial_never_reaches_the_writer(shop: Shop) -> None:
    def forbidden(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        raise AssertionError("a trial reached the writer")

    kind = shop.kind(write=forbidden)
    assert not hasattr(kind.checking(), "write")
    with composed(kind):
        for mode in ImportMode:
            run_id, _ = shop.trial(_file("R-1,1", "R-2,x"), mode)
            assert shop.run(run_id).status == RunStatus.DRY_RUN_READY
    assert shop.effects() == (0, 0, 0, 0, 0)


@pytest.mark.parametrize("mode", list(ImportMode))
def test_2_a_right_taken_away_stops_the_worker(shop: Shop, mode: ImportMode) -> None:
    data = _file("R-1,1", "R-2,1", "R-3,1")

    def write_and_revoke(
        context: KindContext, record: ImportRecord
    ) -> Mapping[str, object]:
        result = shop.write(context, record)
        shop.people.rights[shop.caller.person_id] = set()
        return result

    with composed(shop.kind(write=write_and_revoke)):
        applied = shop.promoted(data, mode)
        if mode is ImportMode.ALL_OR_NOTHING:
            # Removed halfway: the check before completion refuses it all.
            shop.atomic(applied, data)
        else:
            shop.chunk(applied, data, size=1)
            shop.chunk(applied, data, size=1)
        shop.people.rights[shop.caller.person_id] = {RIGHT}
        ended = shop.run(applied)
    assert (ended.status, ended.error_code) == (RunStatus.FAILED, "right_removed")
    assert ended.file_claimed is False
    if mode is ImportMode.ALL_OR_NOTHING:
        assert shop.effects() == (0, 0, 0, 0, 0)
    else:
        assert ended.total_rows == 1
        assert shop.references() == ["R-1"]


# ── 3. promotion ────────────────────────────────────────────────────────────


def test_3_what_may_be_promoted(shop: Shop) -> None:
    mixed = _file("R-1,1", "R-2,x")
    with composed(shop.kind(good_rows_permitted=False)):
        run_id, source = shop.trial(mixed)
        with pytest.raises(PromotionRefused, match="failed row"), shop.tx() as db:
            promote(db, shop.caller, run_id=run_id, source=source)
        with pytest.raises(ImportRefused, match="good_rows_not_permitted"):
            shop.upload(mixed, ImportMode.GOOD_ROWS)

    with composed(shop.kind()):
        run_id, source = shop.trial(mixed, ImportMode.GOOD_ROWS)
        with shop.tx() as db:
            promoted = promote(db, shop.caller, run_id=run_id, source=source)
        assert promoted.run.mode == ImportMode.GOOD_ROWS
        with pytest.raises(PromotionRefused, match="already applied"), shop.tx() as db:
            promote(db, shop.caller, run_id=run_id, source=source)
    # Permission withdrawn after the trial: it can no longer be promoted.
    with composed(shop.kind()):
        other, other_source = shop.trial(_file("R-7,1"), ImportMode.GOOD_ROWS)
    with composed(shop.kind(good_rows_permitted=False)):
        with pytest.raises(ImportRefused), shop.tx() as db:
            promote(db, shop.caller, run_id=other, source=other_source)


def test_3_an_oversized_all_or_nothing_file_is_refused_with_the_limit(
    shop: Shop,
) -> None:
    with shop.tx() as db:
        db.execute(
            text(
                "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, "
                "domain, key, value_type, value_text, is_secret, is_active) VALUES "
                "(gen_random_uuid(), :t, 'tenant', 'imports', :k, 'integer', '2', "
                "false, true)"
            ),
            {"t": shop.tenant_id, "k": ATOMIC_MAX_ROWS.key},
        )
    with composed(shop.kind()):
        run_id, source = shop.trial(_file("R-1,1", "R-2,1", "R-3,1"))
        run = shop.run(run_id)
        assert (run.status, run.error_code) == (RunStatus.FAILED, "row_limit_exceeded")
        assert "limit of 2 rows" in run.error_message
        with pytest.raises(PromotionRefused), shop.tx() as db:
            promote(db, shop.caller, run_id=run_id, source=source)
        # Good rows have a limit of their own.
        good, _ = shop.trial(_file("R-1,1", "R-2,1", "R-3,1"), ImportMode.GOOD_ROWS)
        assert shop.run(good).status == RunStatus.DRY_RUN_READY


def test_3_two_people_promoting_one_trial_make_one_import(shop: Shop) -> None:
    with composed(shop.kind()):
        run_id, source = shop.trial(_file("R-1,1"))
        barrier = threading.Barrier(2)

        def go() -> uuid.UUID:
            with shop.tx() as db:
                barrier.wait(timeout=30)
                return promote(db, shop.caller, run_id=run_id, source=source).run.id

        workers = [_in_thread(go) for _ in range(2)]
        for thread, _ in workers:
            thread.join(timeout=60)
        errors = [result.get("error") for _, result in workers]
        assert sum(error is None for error in errors) == 1
        assert any(isinstance(error, PromotionRefused) for error in errors)
    assert (
        shop.scalar("SELECT count(*) FROM mod_imports.import_runs WHERE NOT dry_run")
        == 1
    )


# ── 4. atomic refusal ───────────────────────────────────────────────────────


def test_4_a_refusal_on_the_last_record_leaves_nothing(shop: Shop) -> None:
    data = _file(*_numbered(201))

    def refuse_the_last(
        context: KindContext, record: ImportRecord
    ) -> Mapping[str, object]:
        result = shop.write(context, record)
        if record.first["reference"] == "R-201":
            raise RowRejected("over_limit", "the account is full", field="amount")
        return result

    with composed(shop.kind(write=refuse_the_last)):
        applied = shop.promoted(data)
        before = shop.effects()
        progress = shop.atomic(applied, data)
        run = shop.run(applied)
        outcomes = shop.outcomes(applied)

    assert len(shop.written) == 201  # all were written, then undone
    assert shop.effects() == before == (0, 0, 0, 0, 0)
    assert progress.status == RunStatus.FAILED
    assert (run.error_row, run.error_field, run.error_code, run.error_message) == (
        202,
        "amount",
        "over_limit",
        "the account is full",
    )
    assert (run.ok_rows, run.failed_rows, run.file_claimed) == (0, 1, False)
    assert outcomes == [(201, "error", "over_limit")]


def test_4_the_same_file_without_the_refusal_saves_everything(shop: Shop) -> None:
    data = _file(*_numbered(201))
    with composed(shop.kind()):
        progress = shop.atomic(shop.promoted(data), data)
    assert (progress.status, progress.ok) == (RunStatus.COMPLETED, 201)
    assert shop.effects() == (201, 201, 201, 202, 201)


@pytest.mark.parametrize("ends", ("commit", "rollback"))
def test_4_a_writer_may_not_end_the_transaction(shop: Shop, ends: str) -> None:
    data = _file("R-1,1", "R-2,1")

    def ending(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        result = shop.write(context, record)
        if record.first["reference"] == "R-2":
            getattr(context.db, ends)()
        return result

    from dotmac_imports import WriterCommitted

    with composed(shop.kind(write=ending)):
        applied = shop.promoted(data)
        with pytest.raises(WriterCommitted):
            shop.atomic(applied, data)
        run = shop.run(applied)
    assert (run.status, run.error_code) == (RunStatus.FAILED, "writer_committed")
    assert shop.effects() == (0, 0, 0, 0, 0)


# ── 5. recovery ─────────────────────────────────────────────────────────────


def test_5_an_unexpected_failure_is_recorded_in_a_new_transaction(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1")

    def breaks(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        result = shop.write(context, record)
        if record.first["reference"] == "R-2":
            raise RuntimeError("secret detail")
        return result

    with composed(shop.kind(write=breaks)):
        applied = shop.promoted(data)
        with pytest.raises(RuntimeError, match="secret detail"):
            shop.atomic(applied, data)
        run = shop.run(applied)
    assert (run.status, run.error_code) == (RunStatus.FAILED, "unexpected_error")
    assert "secret" not in run.error_message
    assert shop.effects() == (0, 0, 0, 0, 0)


def test_5_the_old_worker_cannot_fail_the_replacements_run(shop: Shop) -> None:
    data = _file("R-1,1")
    calls = {"count": 0, "replacement": None}

    def breaks(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        raise RuntimeError("the first worker dies")

    with composed(shop.kind(write=breaks)):
        applied = shop.promoted(data)

        @contextmanager
        def taken_over_before_the_report() -> Iterator[Session]:
            calls["count"] += 1
            if calls["count"] == 3:  # start, apply, then the failure report
                with shop.tx() as db:
                    calls["replacement"] = start_atomic_apply(
                        db, shop.caller, run_id=applied
                    )[1]
            with shop.tx() as db:
                yield db

        with pytest.raises(RuntimeError):
            run_atomic_apply(
                taken_over_before_the_report, shop.caller, run_id=applied, data=data
            )
        assert shop.run(applied).status == RunStatus.RUNNING
        with shop.tx() as db:
            stored = db.get(ImportRun, applied)
            assert stored.worker_token == calls["replacement"]
        old = uuid.uuid4()
        with pytest.raises(RunTakenOver), shop.tx() as db:
            apply_atomic(db, shop.caller, run_id=applied, data=data, token=old)
        with shop.tx() as db:
            issue = ImportIssue("unexpected_error", "late report")
            assert not _fail_atomic_apply(
                db, shop.caller, run_id=applied, token=old, issue=issue
            )
    with composed(shop.kind()):
        with shop.tx() as db:
            progress = apply_atomic(
                db,
                shop.caller,
                run_id=applied,
                data=data,
                token=calls["replacement"],
            )
        assert progress.status == RunStatus.COMPLETED


# ── 6. locks ────────────────────────────────────────────────────────────────


def _account_locks(
    context: KindContext, records: Sequence[ImportRecord]
) -> Sequence[str]:
    return [_account(row) for record in records for row in record.rows]


def _lock_account(context: KindContext, name: str) -> None:
    """A real row lock on an account that is there; it creates nothing."""
    context.db.execute(
        text(
            "SELECT 1 FROM widgets.accounts "
            "WHERE tenant_id = :t AND code = :c FOR UPDATE"
        ),
        {"t": context.tenant_id, "c": name},
    ).one()


def _touch_account(context: KindContext, name: str) -> None:
    """What a writer does: make or change the account, and so hold its row."""
    context.db.execute(
        text(
            "INSERT INTO widgets.accounts (tenant_id, code) VALUES (:t, :c) "
            "ON CONFLICT (tenant_id, code) DO UPDATE SET total = accounts.total"
        ),
        {"t": context.tenant_id, "c": name},
    )


def test_6_account_locks_come_in_one_order_and_before_any_number(shop: Shop) -> None:
    events: dict[uuid.UUID, list[str]] = {}

    def acquire(context: KindContext, name: str) -> None:
        events.setdefault(context.run_id, []).append(name)
        _lock_account(context, name)

    def write(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        events[context.run_id].append("number")
        return shop.write(context, record)

    forward = _file("F-1,1", "F-2,2", "F-3,3")
    backward = _file("B-1,3", "B-2,2", "B-3,1")
    with shop.tx() as db:
        db.execute(
            text(
                "INSERT INTO widgets.accounts (tenant_id, code) "
                "VALUES (:t, 'A0'), (:t, 'A1'), (:t, 'A2')"
            ),
            {"t": shop.tenant_id},
        )
    with composed(shop.kind(locks=_account_locks, acquire=acquire, write=write)):
        first = shop.promoted(forward)
        second = shop.promoted(backward)
        barrier = threading.Barrier(2)

        def go(run_id: uuid.UUID, data: bytes) -> Any:
            barrier.wait(timeout=30)
            return shop.atomic(run_id, data, attempts=1)

        workers = [
            _in_thread(lambda: go(first, forward)),
            _in_thread(lambda: go(second, backward)),
        ]
        assert [_finish(*w).status for w in workers] == [RunStatus.COMPLETED] * 2
    for order in events.values():
        assert order == ["A0", "A1", "A2", "number", "number", "number"]


def test_6_a_deadlock_retries_the_whole_transaction(shop: Shop) -> None:
    """Two writers that lock accounts in opposite orders without declaring
    them: the database kills one, and it is tried again from the start."""
    meet = threading.Barrier(2)
    met: set[uuid.UUID] = set()
    attempts: list[uuid.UUID] = []

    def write(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        attempts.append(context.run_id)
        _touch_account(context, _account(record.rows[0]))
        if context.run_id not in met:
            met.add(context.run_id)
            meet.wait(timeout=60)
        _touch_account(context, _account(record.rows[1]))
        return {}

    def two_rows_as_one(record: ImportRecord) -> str:
        return record.first["reference"]

    forward = _file("F,1", "F,2")
    backward = _file("B,2", "B,1")
    with composed(
        shop.kind(write=write, record_key=("reference",), identity=two_rows_as_one)
    ):
        first = shop.promoted(forward)
        second = shop.promoted(backward)
        workers = [
            _in_thread(lambda: shop.atomic(first, forward)),
            _in_thread(lambda: shop.atomic(second, backward)),
        ]
        assert [_finish(*w).status for w in workers] == [RunStatus.COMPLETED] * 2
    assert len(attempts) == 3


def test_6_deadlock_retries_are_bounded(shop: Shop) -> None:
    calls: list[int] = []

    def always(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
        calls.append(1)
        context.db.execute(
            text("DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '40P01'; END $$")
        )
        return {}

    data = _file("R-1,1")
    with composed(shop.kind(write=always)):
        applied = shop.promoted(data)
        with pytest.raises(DBAPIError):
            shop.atomic(applied, data, attempts=3)
        run = shop.run(applied)
    assert len(calls) == 3
    assert (run.status, run.error_code) == (RunStatus.FAILED, "deadlock")


# ── 7. repeats ──────────────────────────────────────────────────────────────


def test_7_one_file_is_applied_once_at_a_time_and_warned_about_later(
    shop: Shop,
) -> None:
    data = _file("R-1,1", "R-2,1")
    with composed(shop.kind()):
        other = shop.people.add(RIGHT)
        first_trial, first_source = shop.trial(data)
        second_trial, second_source = shop.trial(data, caller=other)
        barrier = threading.Barrier(2)

        def go(
            run_id: uuid.UUID, source: SourceDocument, caller: ImportCaller
        ) -> uuid.UUID:
            with shop.tx() as db:
                barrier.wait(timeout=30)
                return promote(db, caller, run_id=run_id, source=source).run.id

        workers = [
            _in_thread(lambda: go(first_trial, first_source, shop.caller)),
            _in_thread(lambda: go(second_trial, second_source, other)),
        ]
        for thread, _ in workers:
            thread.join(timeout=60)
        winners = [r["value"] for _, r in workers if "value" in r]
        losers = [r["error"] for _, r in workers if "error" in r]
        assert len(winners) == 1
        assert [type(error) for error in losers] == [FileBeingApplied]

        with shop.tx() as db:
            owner = shop.people.caller(
                uuid.UUID(
                    str(
                        db.execute(
                            text(
                                "SELECT created_by FROM mod_imports.import_runs "
                                "WHERE id = :id"
                            ),
                            {"id": winners[0]},
                        ).scalar_one()
                    )
                )
            )
        done = run_atomic_apply(shop.tx, owner, run_id=winners[0], data=data)
        assert done.status == RunStatus.COMPLETED
        # The same file again: a warning naming the earlier import, not a refusal.
        shop.people.rights[shop.caller.person_id] |= {SEE_ALL_PERMISSION}
        again, again_source = shop.trial(data)
        with shop.tx() as db:
            promoted = promote(db, shop.caller, run_id=again, source=again_source)
        assert [item.run_id for item in promoted.earlier] == winners
        progress = shop.atomic(promoted.run.id, data)
    assert (progress.status, progress.skipped) == (RunStatus.COMPLETED, 2)
    assert shop.references() == ["R-1", "R-2"]


@pytest.mark.parametrize("mode", list(ImportMode))
def test_7_a_record_in_two_files_at_once_is_made_once(
    shop: Shop, mode: ImportMode
) -> None:
    left = _file("SHARED,1", "L-1,1")
    right = _file("SHARED,1", "P-1,1")
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        other = shop.people.add(RIGHT)
        first = shop.promoted(left, mode)
        second = shop.promoted(right, mode, caller=other)

        def go(run_id: uuid.UUID, data: bytes) -> Any:
            caller = other if run_id == second else shop.caller
            if mode is ImportMode.ALL_OR_NOTHING:
                return run_atomic_apply(shop.tx, caller, run_id=run_id, data=data)
            with shop.tx() as db:
                return apply_next_chunk(db, caller, run_id=run_id, data=data)

        one = _in_thread(lambda: go(first, left))
        assert gate.reached.wait(timeout=60)
        two = _in_thread(lambda: go(second, right))
        two[0].join(timeout=2.0)
        assert two[0].is_alive(), "the second import should wait for the record"
        gate.open.set()
        assert _finish(*one).status == RunStatus.COMPLETED
        second_progress = _finish(*two)
    assert (second_progress.status, second_progress.skipped) == (
        RunStatus.COMPLETED,
        1,
    )
    assert shop.references() == ["L-1", "P-1", "SHARED"]


# ── 8. cancelling and resume ────────────────────────────────────────────────


def test_8_a_waiting_run_is_cancelled_and_a_late_worker_does_nothing(
    shop: Shop,
) -> None:
    data = _file("R-1,1")
    with composed(shop.kind()):
        unchecked, _ = shop.upload(data)
        assert shop.cancel(unchecked).status == RunStatus.CANCELLED
        with shop.tx() as db:
            late = validate_next_chunk(db, shop.caller, run_id=unchecked, data=data)
        assert (late.status, late.processed) == (RunStatus.CANCELLED, 0)

        applied = shop.promoted(data)
        assert shop.cancel(applied).status == RunStatus.CANCELLED
        assert shop.atomic(applied, data).status == RunStatus.CANCELLED
        assert shop.run(applied).file_claimed is False
    assert shop.effects() == (0, 0, 0, 0, 0)


def test_8_an_all_or_nothing_import_cannot_be_stopped_once_applying(
    shop: Shop,
) -> None:
    data = _file("R-1,1", "R-2,1")
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        applied = shop.promoted(data)
        worker = _in_thread(lambda: shop.atomic(applied, data))
        assert gate.reached.wait(timeout=60)
        with pytest.raises(CancelRefused):
            shop.cancel(applied)
        gate.open.set()
        assert _finish(*worker).status == RunStatus.COMPLETED
        assert shop.cancel(applied).status == RunStatus.COMPLETED


def test_8_good_rows_finishes_the_present_group_then_stops(shop: Shop) -> None:
    data = _file("R-1,1", "R-2,1", "R-3,1", "R-4,1")
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        worker = _in_thread(lambda: shop.chunk(applied, data, size=2))
        assert gate.reached.wait(timeout=60)
        asked = _finish(*_in_thread(lambda: shop.cancel(applied)))
        assert asked.status != RunStatus.CANCELLED  # asked, not waited for
        gate.open.set()
        progress = _finish(*worker)
        assert (progress.status, progress.ok) == (RunStatus.CANCELLED, 2)
        late = shop.chunk(applied, data, size=2)
        assert (late.status, late.processed) == (RunStatus.CANCELLED, 2)
    assert shop.references() == ["R-1", "R-2"]
    assert [n for n, _, _ in _outcomes(shop, applied)] == [1, 2]


def _outcomes(shop: Shop, run_id: uuid.UUID) -> list[tuple[int, str, str | None]]:
    with composed(shop.kind()):
        return shop.outcomes(run_id)


def test_8_a_cancel_that_loses_to_the_last_group_leaves_completed(
    shop: Shop,
) -> None:
    data = _file("R-1,1", "R-2,1")
    gate = Gate(shop)
    with composed(shop.kind(write=gate.write)):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        worker = _in_thread(lambda: shop.chunk(applied, data, size=2))
        assert gate.reached.wait(timeout=60)
        shop.cancel(applied)
        gate.open.set()
        assert _finish(*worker).status == RunStatus.COMPLETED
        assert shop.run(applied).status == RunStatus.COMPLETED


@pytest.mark.parametrize(
    ("rows", "status"),
    (
        (("R-1,1", "R-2,1", "R-3,1"), RunStatus.COMPLETED),
        (("R-1,1", "R-2,x", "R-3,1"), RunStatus.COMPLETED_WITH_ERRORS),
    ),
)
def test_8_a_restarted_worker_resumes_and_ends_exactly(
    shop: Shop, rows: tuple[str, ...], status: RunStatus
) -> None:
    data = _file(*rows)
    with composed(shop.kind()):
        applied = shop.promoted(data, ImportMode.GOOD_ROWS)
        shop.chunk(applied, data, size=1)
        shop.engine.dispose()  # the worker is gone; a new one connects
        while not shop.chunk(applied, data, size=1).is_complete:
            pass
        assert shop.run(applied).status == status
    assert shop.written == [row.split(",")[0] for row in rows if not row.endswith("x")]


GROUPED = ("A,1", "A,2", "B,1", "B,2", "C,1", "D,1")


def _grouped_kind(shop: Shop, **changes: Any) -> ImportKind:
    return shop.kind(record_key=("reference",), **changes)


def _parts(
    shop: Shop, data: bytes, partition_rows: int = 3
) -> tuple[uuid.UUID, SourceDocument, dict[uuid.UUID, bytes]]:
    source = SourceDocument(
        file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
    )
    stored: dict[uuid.UUID, bytes] = {}
    descriptors = []
    for payload in iter_csv_partitions(
        source,
        open_source=lambda: io.BytesIO(data),
        partition_rows=partition_rows,
        record_columns=("Ref No",),
    ):
        file_id = uuid.uuid4()
        stored[file_id] = payload.data
        descriptors.append(
            PartitionDescriptor(
                payload.ordinal,
                payload.start_row,
                payload.row_count,
                file_id,
                payload.checksum_sha256,
                len(payload.data),
            )
        )
    with shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=KIND,
            source=source,
            mapping=ColumnMapping((("amount", "Amount Paid"), ("reference", "Ref No"))),
            mode=ImportMode.GOOD_ROWS,
        )
        register_partition_plan(
            db, shop.caller, run_id=run.id, source=source, descriptors=descriptors
        )
        return run.id, source, stored


def _claim(shop: Shop, run_id: uuid.UUID, stored: dict[uuid.UUID, bytes]) -> Any:
    with shop.tx() as db:
        claim = claim_partition(db, shop.caller, run_id=run_id)
    if claim is None:
        return None
    return read_claimed_partition(
        claim, open_partition=lambda file_id: io.BytesIO(stored[file_id])
    )


def _settle_all(
    shop: Shop, run_id: uuid.UUID, stored: dict[uuid.UUID, bytes], dry_run: bool
) -> None:
    settle = validate_claimed_partition if dry_run else apply_claimed_partition
    while (prepared := _claim(shop, run_id, stored)) is not None:
        with shop.tx() as db:
            settle(db, shop.caller, prepared)


def _ready_in_parts(shop: Shop) -> tuple[uuid.UUID, dict[uuid.UUID, bytes]]:
    run_id, source, stored = _parts(shop, _file(*GROUPED), partition_rows=2)
    _settle_all(shop, run_id, stored, dry_run=True)
    with shop.tx() as db:
        applied = promote(db, shop.caller, run_id=run_id, source=source).run
        return applied.id, stored


def test_8_parts_never_split_a_record(shop: Shop) -> None:
    with composed(_grouped_kind(shop)):
        applied, stored = _ready_in_parts(shop)
        with shop.tx() as db:
            sizes = db.execute(
                text(
                    "SELECT row_count FROM mod_imports.import_partitions "
                    "WHERE run_id = :run ORDER BY ordinal"
                ),
                {"run": applied},
            ).scalars()
            assert list(sizes) == [2, 2, 2]
        _settle_all(shop, applied, stored, dry_run=False)
        run = shop.run(applied)
    assert (run.status, run.ok_rows) == (RunStatus.COMPLETED, 6)
    assert shop.references() == ["A", "A", "B", "B", "C", "D"]

    with pytest.raises(PartitionPlanInvalid, match="next to each other"):
        _parts(shop, _file("Z,1", "Y,1", "Z,2"))


def test_8_a_plan_that_splits_a_record_is_refused_at_settlement(shop: Shop) -> None:
    data = _file("A,1", "A,2")
    with composed(_grouped_kind(shop)):
        source = SourceDocument(
            file_id=uuid.uuid4(), checksum_sha256=hashlib.sha256(data).hexdigest()
        )
        stored: dict[uuid.UUID, bytes] = {}
        descriptors = []
        for payload in iter_csv_partitions(
            source, open_source=lambda: io.BytesIO(data), partition_rows=1
        ):
            file_id = uuid.uuid4()
            stored[file_id] = payload.data
            descriptors.append(
                PartitionDescriptor(
                    payload.ordinal,
                    payload.start_row,
                    payload.row_count,
                    file_id,
                    payload.checksum_sha256,
                    len(payload.data),
                )
            )
        with shop.tx() as db:
            run = create_dry_run(
                db,
                shop.caller,
                kind=KIND,
                source=source,
                mapping=ColumnMapping(
                    (("amount", "Amount Paid"), ("reference", "Ref No"))
                ),
                mode=ImportMode.GOOD_ROWS,
            )
            register_partition_plan(
                db, shop.caller, run_id=run.id, source=source, descriptors=descriptors
            )
        with pytest.raises(PartitionPlanInvalid, match="split"):
            _settle_all(shop, run.id, stored, dry_run=True)
        assert shop.run(run.id).status == RunStatus.RUNNING


def test_8_in_parts_the_present_part_finishes_and_no_other_starts(
    shop: Shop,
) -> None:
    with composed(_grouped_kind(shop)):
        applied, stored = _ready_in_parts(shop)
        present = _claim(shop, applied, stored)
        assert shop.cancel(applied).status != RunStatus.CANCELLED
        with pytest.raises(PartitionHeld):
            _claim(shop, applied, stored)
        with shop.tx() as db:
            progress = apply_claimed_partition(db, shop.caller, present)
        assert progress.run_complete is False
        run = shop.run(applied)
        assert (run.status, run.ok_rows) == (RunStatus.CANCELLED, 2)
        assert _claim(shop, applied, stored) is None
    assert shop.references() == ["A", "A"]


def test_8_a_late_part_worker_cannot_reopen_a_cancelled_run(shop: Shop) -> None:
    with composed(_grouped_kind(shop)):
        applied, stored = _ready_in_parts(shop)
        late = _claim(shop, applied, stored)
        with shop.tx() as db:
            db.execute(
                text(
                    "UPDATE mod_imports.import_partitions SET leased_until = "
                    ":past WHERE lease_token = :token"
                ),
                {
                    "past": datetime.now(UTC) - timedelta(minutes=1),
                    "token": late.claim.lease_token,
                },
            )
        assert shop.cancel(applied).status == RunStatus.CANCELLED
        with pytest.raises(PartitionClaimLost), shop.tx() as db:
            apply_claimed_partition(db, shop.caller, late)
        assert shop.run(applied).status == RunStatus.CANCELLED
    assert shop.references() == []


def test_8_cancel_racing_the_last_part_ends_completed(shop: Shop) -> None:
    gate = Gate(shop)
    with composed(_grouped_kind(shop, write=gate.write)):
        run_id, source, stored = _parts(shop, _file("A,1", "A,2"))
        _settle_all(shop, run_id, stored, dry_run=True)
        with shop.tx() as db:
            applied = promote(db, shop.caller, run_id=run_id, source=source).run.id
        prepared = _claim(shop, applied, stored)

        def settle() -> Any:
            with shop.tx() as db:
                return apply_claimed_partition(db, shop.caller, prepared)

        worker = _in_thread(settle)
        assert gate.reached.wait(timeout=60)
        _finish(*_in_thread(lambda: shop.cancel(applied)))
        gate.open.set()
        assert _finish(*worker).run_complete
        assert shop.run(applied).status == RunStatus.COMPLETED


def test_8_a_kind_that_needs_the_whole_file_is_not_made_in_parts(shop: Shop) -> None:
    def balanced(
        context: KindContext, records: Sequence[ImportRecord]
    ) -> Sequence[ImportIssue]:
        total = sum(int(r["amount"]) for rec in records for r in rec.rows)
        return () if total == 0 else (ImportIssue("not_balanced", "does not balance"),)

    with composed(shop.kind(check_file=balanced)):
        with pytest.raises(InvalidRunState, match="whole file"):
            _parts(shop, _file("A,1"))
        run_id, source = shop.trial(_file("R-1,1"))
        run = shop.run(run_id)
    assert (run.status, run.error_code) == (RunStatus.FAILED, "not_balanced")
