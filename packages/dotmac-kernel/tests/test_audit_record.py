"""Changed values go to the audit in the change's own transaction.

SQLite always; PostgreSQL too when ``AUDIT_RECORD_PG_URL`` names a throwaway
database (the tables are created and dropped by the test).
"""

from __future__ import annotations

import copy
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import audit_actions, audit_record
from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import (
    BULK_ROW_LIMIT,
    UnrecordedWriteError,
    as_one_line,
    install_celery_job_actor,
    job_actor,
    refuse_unrecorded_cascades,
    set_audit_actor,
    unrecorded_cascades,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.source_applications import (
    clear_host_application,
    install_host_application,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
)

from alembic import command
from alembic.config import Config


class _Base(DeclarativeBase):
    pass


@audited()
class _Account(_Base):
    __tablename__ = "audit_probe_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    name: Mapped[str] = mapped_column(sa.String(80))
    notes: Mapped[str | None] = mapped_column(sa.Text())
    visits: Mapped[int] = mapped_column(default=0)
    lines: Mapped[list[_Line]] = relationship(cascade="all, delete-orphan")


@audited()
class _Line(_Base):
    __tablename__ = "audit_probe_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    account_id: Mapped[int] = mapped_column(sa.ForeignKey("audit_probe_accounts.id"))
    label: Mapped[str] = mapped_column(sa.String(40))


URLS = ["sqlite://"]
if os.getenv("AUDIT_RECORD_PG_URL"):
    URLS.append(os.environ["AUDIT_RECORD_PG_URL"])


@pytest.fixture(params=URLS, ids=lambda url: url.split(":")[0])
def engine(request: pytest.FixtureRequest) -> Iterator[sa.Engine]:
    engine = sa.create_engine(request.param)
    tables = [Tenant.__table__, AuditEvent.__table__, DomainSetting.__table__]
    for table in tables:
        table.create(engine)
    _Base.metadata.create_all(engine)
    install_host_application("dotmac_starter_mt")
    yield engine
    clear_host_application()
    _Base.metadata.drop_all(engine)
    for table in reversed(tables):
        table.drop(engine)
    engine.dispose()


@pytest.fixture
def tenant(engine: sa.Engine) -> UUID:
    with Session(engine) as db:
        row = Tenant(id=uuid4(), slug="probe", name="Probe")
        db.add(row)
        db.commit()
        return row.id


def _session(engine: sa.Engine) -> Session:
    db = Session(engine)
    set_audit_actor(db, actor_type="user", actor_id="person-1", actor_label="Ada")
    return db


def _events(engine: sa.Engine) -> list[AuditEvent]:
    with Session(engine) as db:
        rows = list(db.scalars(sa.select(AuditEvent)))
        db.expunge_all()
        return rows


def _changes(event: AuditEvent) -> dict[str, dict]:
    return {c["field"]: c for c in event.details["changes"]}


def _make(db: Session, tenant: UUID, **values: object) -> _Account:
    account = _Account(tenant_id=tenant, name="one", **values)
    db.add(account)
    db.commit()
    return account


def test_create_change_delete(engine: sa.Engine, tenant: UUID) -> None:
    with _session(engine) as db:
        account = _make(db, tenant, notes="said in private")
        account.name = "two"  # expired by the commit: the old value is read
        account.notes = "another private thing"
        db.commit()
        db.delete(account)
        db.commit()
    created, changed, deleted = sorted(
        _events(engine),
        key=lambda e: ["record.created", "record.changed", "record.deleted"].index(
            e.action
        ),
    )
    assert (created.actor_id, created.actor_label) == ("person-1", "Ada")
    assert created.entity_type == "audit_probe_accounts"
    assert created.entity_id == changed.entity_id == deleted.entity_id
    assert _changes(created)["name"] == {"field": "name", "new": "one"}
    assert _changes(changed)["name"] == {"field": "name", "old": "one", "new": "two"}
    assert _changes(changed)["notes"] == {"field": "notes", "private": True}
    assert deleted.details == {"changes": []}
    assert "private thing" not in str([e.details for e in (created, changed)])


def test_a_value_worked_out_by_the_database_is_named(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        account = _make(db, tenant)
        account.visits = _Account.visits + 1
        db.commit()
    changed = [e for e in _events(engine) if e.action == "record.changed"]
    assert _changes(changed[0])["visits"] == {
        "field": "visits",
        "old": 0,
        "computed": True,
    }


def test_saving_without_a_change_writes_nothing(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        account = _make(db, tenant)
        account.name = "one"
        db.commit()
    assert [e.action for e in _events(engine)] == ["record.created"]


def test_rows_removed_by_a_cascade_are_recorded(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        account = _make(db, tenant, lines=[_Line(tenant_id=tenant, label="a")])
        db.delete(account)
        db.commit()
    assert sorted((e.action, e.entity_type) for e in _events(engine))[2:] == [
        ("record.deleted", "audit_probe_accounts"),
        ("record.deleted", "audit_probe_lines"),
    ]


@pytest.mark.parametrize("abandon", ["rollback", "savepoint"])
def test_a_rolled_back_change_leaves_no_line(
    engine: sa.Engine, tenant: UUID, abandon: str
) -> None:
    with _session(engine) as db:
        account = _make(db, tenant)
        nested = db.begin_nested() if abandon == "savepoint" else None
        account.name = "two"
        db.flush()
        assert db.scalar(sa.select(sa.func.count()).select_from(AuditEvent)) == 2
        (nested or db).rollback()
        db.commit()
    assert [e.action for e in _events(engine)] == ["record.created"]


def test_no_actor_no_change(engine: sa.Engine, tenant: UUID) -> None:
    with Session(engine) as db:
        db.add(_Account(tenant_id=tenant, name="one"))
        with pytest.raises(UnrecordedWriteError, match="set_audit_actor"):
            db.commit()
    with Session(engine) as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(_Account)) == 0


def test_an_audit_line_that_cannot_be_written_fails_the_change(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        account = _make(db, tenant)
        with engine.begin() as connection:
            AuditEvent.__table__.drop(connection)
        try:
            account.name = "two"
            with pytest.raises(sa.exc.DBAPIError):
                db.commit()
            db.rollback()
            assert account.name == "one"
        finally:
            db.rollback()
            AuditEvent.__table__.create(engine)


@pytest.mark.parametrize(
    "write",
    [
        lambda db: db.execute(sa.update(_Account), [{"id": 1, "name": "bulk"}]),
        lambda db: db.execute(sa.insert(_Account), [{"name": "bulk", "id": 99}]),
        lambda db: db.connection().execute(
            sa.update(_Account.__table__).values(visits=9)
        ),
        lambda db: db.execute(sa.text("UPDATE audit_probe_accounts SET name = 'x'")),
        lambda db: db.bulk_save_objects([_Account(id=98, name="bulk")]),
    ],
    ids=["by_key", "insert", "core", "text", "bulk_save"],
)
def test_a_write_past_the_orm_is_refused(
    engine: sa.Engine, tenant: UUID, write
) -> None:
    with _session(engine) as db:
        _make(db, tenant)
        with pytest.raises(UnrecordedWriteError):
            write(db)
        db.rollback()
        assert db.scalars(sa.select(_Account.name)).all() == ["one"]


def test_a_failed_flush_does_not_leave_bulk_writes_allowed(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        _make(db, tenant)
        db.add(_Account(tenant_id=tenant, name=None))  # refused by the database
        with pytest.raises(sa.exc.IntegrityError):
            db.commit()
        db.rollback()
        with pytest.raises(UnrecordedWriteError):
            db.execute(sa.update(_Account.__table__).values(name="bulk"))


def test_cost_of_a_thousand_rows(engine: sa.Engine, tenant: UUID) -> None:
    """Prints insert and update time and the statement count."""
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    with _session(engine) as db:
        rows = [_Account(tenant_id=tenant, name=f"n{i}") for i in range(1000)]
        db.add_all(rows)
        started = time.perf_counter()
        db.flush()
        inserted = time.perf_counter() - started
        for row in rows:
            row.name += "x"
        statements.clear()
        started = time.perf_counter()
        db.flush()
        updated = time.perf_counter() - started
        assert len(statements) < 20
        assert db.scalar(sa.select(sa.func.count()).select_from(AuditEvent)) == 2000
        db.rollback()
    print(f"insert {inserted:.3f}s update {updated:.3f}s")


def test_a_private_and_tenant_column_on_create(engine: sa.Engine, tenant: UUID) -> None:
    with _session(engine) as db:
        _make(db, tenant, notes="words")
    changes = _changes(_events(engine)[0])
    assert "tenant_id" not in changes
    assert changes["notes"] == {"field": "notes", "private": True}


@pytest.fixture
def own_declarations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tables a test declares are not recorded in the rest of the process."""
    for name in ("_recorded", "_tables_recorded", "_registries"):
        value = getattr(audit_record, name)
        monkeypatch.setattr(
            audit_record,
            name,
            copy.deepcopy(value) if name == "_recorded" else set(value),
        )
    monkeypatch.setattr(audit_record, "_links", None)


@pytest.mark.parametrize("related", [True, False], ids=["related", "unrelated"])
def test_a_cascading_parent_is_deleted_only_through_the_orm(
    related: bool, own_declarations: None
) -> None:
    class Local(DeclarativeBase):
        pass

    class Folder(Local):
        __tablename__ = f"audit_folders_{int(related)}"

        id: Mapped[int] = mapped_column(primary_key=True)

    @audited()
    class Sheet(Local):
        __tablename__ = f"audit_sheets_{int(related)}"

        id: Mapped[int] = mapped_column(primary_key=True)
        tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
        folder_id: Mapped[int] = mapped_column(
            sa.ForeignKey(Folder.__table__.c.id, ondelete="CASCADE")
        )

    if related:
        Folder.sheets = relationship(Sheet, cascade="all, delete-orphan")
    missing = unrecorded_cascades()
    assert (f"audit_sheets_{int(related)}" not in str(missing)) is related
    if not related:  # refused at start, too
        with pytest.raises(UnrecordedWriteError, match="audit_sheets_0"):
            refuse_unrecorded_cascades()

    engine = sa.create_engine("sqlite://")
    Local.metadata.create_all(engine)
    AuditEvent.__table__.create(engine)
    install_host_application("dotmac_starter_mt")
    try:
        with _session(engine) as db:
            tenant = uuid4()
            db.add(Folder(id=1))
            db.flush()
            db.add(Sheet(id=1, tenant_id=tenant, folder_id=1))
            db.commit()
            with pytest.raises(UnrecordedWriteError):
                db.execute(sa.delete(Folder))
            db.rollback()
            db.delete(db.get(Folder, 1))
            if related:
                db.commit()
                actions = db.scalars(sa.select(AuditEvent.action)).all()
                assert sorted(actions) == ["record.created", "record.deleted"]
            else:
                with pytest.raises(UnrecordedWriteError, match="relationship"):
                    db.commit()
    finally:
        clear_host_application()


def _others(engine: sa.Engine) -> list[AuditEvent]:
    return [e for e in _events(engine) if e.action != "record.created"]


def test_bulk_update_and_delete_are_recorded_row_by_row(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        first = _make(db, tenant, notes="said in private").id
        second = _make(db, tenant, visits=5).id
        changed = db.execute(
            sa.update(_Account)
            .where(_Account.visits == 0)
            .values(visits=_Account.visits + 3, notes="other words")
        )
        assert changed.rowcount == 1
        returned = db.scalars(
            sa.update(_Account)
            .where(_Account.id == second)
            .values(name="two")
            .returning(_Account.id)
        ).all()
        assert returned == [second]
        assert db.query(_Account).filter(_Account.id == second).delete() == 1
        db.commit()
    events = _others(engine)
    by_action = {(e.action, e.entity_id): e for e in events}
    assert len(events) == 3
    one = _changes(by_action[("record.changed", str(first))])
    assert one["visits"] == {"field": "visits", "old": 0, "new": 3}
    assert one["notes"] == {"field": "notes", "private": True}
    two = _changes(by_action[("record.changed", str(second))])
    assert two["name"] == {"field": "name", "old": "one", "new": "two"}
    assert by_action[("record.deleted", str(second))].details == {"changes": []}
    assert "other words" not in str([e.details for e in events])


def test_above_the_limit_a_bulk_change_is_one_line_or_nothing(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        db.add(
            DomainSetting(
                domain=BULK_ROW_LIMIT.domain,
                key=BULK_ROW_LIMIT.key,
                value_type="integer",
                value_text="2",
            )
        )
        for _ in range(3):
            _make(db, tenant)
        statement = (
            sa.update(_Account)
            .where(_Account.name == "one", _Account.tenant_id == tenant)
            .values(name="secret-ish value", notes="words")
        )
        with pytest.raises(UnrecordedWriteError, match="as_one_line"):
            db.execute(statement)
        db.rollback()
        assert _others(engine) == []
        assert db.execute(as_one_line(statement)).rowcount == 3
        db.commit()
    (line,) = _others(engine)
    assert (line.action, line.entity_id) == ("record.changed", None)
    assert line.details["count"] == 3
    assert line.details["columns"] == ["name", "notes"]
    assert "audit_probe_accounts.name = " in line.details["condition"]
    assert "one" not in line.details["condition"]
    assert "secret-ish" not in str(line.details)


@pytest.mark.skipif(len(URLS) == 1, reason="needs AUDIT_RECORD_PG_URL")
def test_many_writers_at_once_never_deadlock() -> None:
    engine = sa.create_engine(URLS[1], pool_size=20)
    tables = [Tenant.__table__, AuditEvent.__table__, DomainSetting.__table__]
    for table in tables:
        table.create(engine)
    _Base.metadata.create_all(engine)
    install_host_application("dotmac_starter_mt")
    try:
        tenant = uuid4()
        with _session(engine) as db:
            db.add(Tenant(id=tenant, slug="probe", name="Probe"))
            db.commit()
            ids = [_make(db, tenant).id for _ in range(5)]
        failures: list[BaseException] = []
        start = threading.Barrier(16)

        def work(number: int) -> None:
            try:
                for turn in range(5):
                    with _session(engine) as db:
                        start.wait(timeout=60)
                        target = ids[(number // 2 + turn) % 5]
                        # A line first: it holds its account against deletion.
                        db.add(_Line(tenant_id=tenant, account_id=target, label="l"))
                        db.flush()
                        if number % 2:
                            # Worked out by the database: no update is lost.
                            row = db.get(_Account, target)
                            row.visits = _Account.visits + 1
                        else:
                            db.execute(
                                sa.update(_Account)
                                .where(_Account.id == target)
                                .values(visits=_Account.visits + 1)
                            )
                        db.commit()
                # Many rows at once, the condition written either way round.
                with _session(engine) as db:
                    start.wait(timeout=60)
                    wanted = ids if number % 2 else ids[::-1]
                    db.execute(
                        sa.update(_Account)
                        .where(_Account.id.in_(wanted))
                        .values(visits=_Account.visits + 1)
                    )
                    db.commit()
            except BaseException as exc:  # collected for the assertion
                failures.append(exc)
                start.abort()

        threads = [threading.Thread(target=work, args=(n,)) for n in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=300)
        assert failures == []
        with Session(engine) as db:
            assert db.scalar(sa.select(sa.func.sum(_Account.visits))) == 16 * 10
    finally:
        clear_host_application()
        _Base.metadata.drop_all(engine)
        for table in reversed(tables):
            table.drop(engine)
        engine.dispose()


class _Signal:
    def connect(self, receiver, weak=False) -> None:
        self.send = receiver


def test_a_running_job_is_the_actor_when_no_person_is(
    engine: sa.Engine, tenant: UUID
) -> None:
    signals = SimpleNamespace(task_prerun=_Signal(), task_postrun=_Signal())
    install_celery_job_actor(signals)
    with Session(engine) as db:
        db.add(_Account(tenant_id=tenant, name="one"))
        with pytest.raises(UnrecordedWriteError):
            db.commit()
        db.rollback()
        signals.task_prerun.send(task_id="1", task=SimpleNamespace(name="dunning"))
        db.add(_Account(tenant_id=tenant, name="one"))
        db.commit()
        db.execute(sa.update(_Account).where(_Account.name == "one").values(visits=1))
        db.commit()
        signals.task_postrun.send(task_id="1")
        with pytest.raises(UnrecordedWriteError):
            db.execute(
                sa.update(_Account).where(_Account.name == "one").values(visits=2)
            )
            db.commit()
        db.rollback()
        with job_actor("nightly"):
            set_audit_actor(db, actor_type="user", actor_id="p", actor_label="Ada")
            db.execute(
                sa.update(_Account).where(_Account.name == "one").values(visits=3)
            )
            db.commit()
    events = sorted(_events(engine), key=lambda e: e.actor_label)
    assert [(e.actor_type, e.actor_label) for e in events] == [
        ("user", "Ada"),
        ("system", "job: dunning"),
        ("system", "job: dunning"),
    ]


_ENV = """
from alembic import context
from dotmac_kernel.migrations.environment import run_online_migrations

run_online_migrations(context, context.config.attributes["connection"])
"""
_REVISION = """
from alembic import op

revision = "0001_fill"
down_revision = None


def upgrade() -> None:
    op.execute("UPDATE audit_probe_accounts SET visits = 7")
    op.execute("UPDATE audit_probe_accounts SET visits = 8")
"""


def test_alembic_records_a_migration_as_one_line(
    engine: sa.Engine, tenant: UUID, tmp_path: Path
) -> None:
    (tmp_path / "versions").mkdir()
    (tmp_path / "env.py").write_text(_ENV)
    (tmp_path / "versions" / "0001_fill.py").write_text(_REVISION)
    with _session(engine) as db:
        _make(db, tenant)
        _make(db, tenant)
    config = Config()
    config.set_main_option("script_location", str(tmp_path))
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        connection.commit()
    (line,) = _others(engine)
    assert (line.action, line.actor_label) == (
        "record.migrated",
        "changed by migration 0001_fill",
    )
    assert line.entity_type == "audit_probe_accounts"
    with engine.connect() as connection:
        connection.execute(sa.text("DROP TABLE alembic_version"))
        connection.commit()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE /* why */ audit_probe_accounts SET name = 'x'",
        "UPDATE -- why\naudit_probe_accounts SET name = 'x'",
        "SELECT '--'; DELETE FROM audit_probe_accounts",
        "TRUNCATE other, ONLY public.audit_probe_accounts",
        "COPY audit_probe_accounts (name) FROM STDIN",
    ],
)
def test_a_disguised_write_is_refused(statement: str) -> None:
    written = {name for _, _, name in audit_record._writes(statement)}
    assert "audit_probe_accounts" in written


def test_reading_is_not_taken_for_writing() -> None:
    assert audit_record._writes("COPY audit_probe_accounts TO STDOUT") == []
    assert audit_record._writes("SELECT 1 /* update audit_probe_accounts */") == []


def test_a_kept_session_does_not_carry_a_person_into_the_next_job(
    engine: sa.Engine, tenant: UUID
) -> None:
    with Session(engine) as db:
        with job_actor("first"):
            set_audit_actor(db, actor_type="user", actor_id="p", actor_label="Ada")
            db.add(_Account(tenant_id=tenant, name="one"))
            db.commit()
        db.add(_Account(tenant_id=tenant, name="nobody"))
        with pytest.raises(UnrecordedWriteError):
            db.commit()
        db.rollback()
        with job_actor("first"):
            db.add(_Account(tenant_id=tenant, name="two"))
            db.commit()
    assert sorted(e.actor_label for e in _events(engine)) == ["Ada", "job: first"]


def test_an_unfit_line_does_not_fail_the_change(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        set_audit_actor(db, actor_type="user", actor_id="p", actor_label="A" * 400)
        _make(db, tenant)
    (line,) = _events(engine)
    assert line.actor_label == "A" * 160
    long = audit_record._number("x" * 500)
    assert len(long) == 120 and long != audit_record._number("x" * 501)
    assert audit_record._plain(float("nan")) == "nan"


@pytest.mark.parametrize(
    "statement",
    [
        sa.update(_Account).values(name="bulk"),
        as_one_line(sa.update(_Account).values(name="bulk")),
        sa.delete(_Account),
        as_one_line(sa.delete(_Account)),
    ],
    ids=["update", "one_line_update", "delete", "one_line_delete"],
)
def test_a_refused_bulk_write_has_not_happened(
    engine: sa.Engine, tenant: UUID, statement
) -> None:
    with _session(engine) as db:
        _make(db, tenant)
    with Session(engine) as db:  # nobody named; the error is caught
        with pytest.raises(UnrecordedWriteError):
            db.execute(statement)
        db.commit()
        assert db.scalars(sa.select(_Account.name)).all() == ["one"]
    assert _others(engine) == []


def test_a_bulk_write_whose_lines_fail_is_undone(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        _make(db, tenant)
        with pytest.raises(UnrecordedWriteError, match="no longer be read"):
            db.execute(sa.update(_Account).values(id=_Account.id + 100))
        db.commit()
        assert db.scalars(sa.select(_Account.name)).all() == ["one"]
        assert db.scalar(sa.select(_Account.id)) < 100
    assert _others(engine) == []


@pytest.mark.parametrize("matching", [3, 0])
def test_a_one_line_write_counts_the_rows_it_wrote(
    engine: sa.Engine, tenant: UUID, matching: int
) -> None:
    """A row that starts to match between the count and the write."""
    with _session(engine) as db:
        for _ in range(matching):
            _make(db, tenant)

        def meanwhile(conn, cursor, statement, parameters, context, many) -> None:
            if statement.startswith("UPDATE audit_probe_accounts"):
                conn.connection.cursor().execute(
                    "INSERT INTO audit_probe_accounts (id, tenant_id, name, visits) "
                    f"VALUES (500, '{_stored(engine, tenant)}', 'one', 0)"
                )

        sa.event.listen(engine, "before_cursor_execute", meanwhile)
        statement = sa.update(_Account).where(_Account.name == "one")
        changed = db.execute(as_one_line(statement.values(name="two"))).rowcount
        sa.event.remove(engine, "before_cursor_execute", meanwhile)
        db.commit()
    lines = _others(engine)
    assert changed == sum(line.details["count"] for line in lines)
    assert changed == (matching + 1 if matching else 0)


def _stored(engine: sa.Engine, tenant: UUID) -> str:
    return tenant.hex if engine.dialect.name == "sqlite" else str(tenant)


def test_rows_beyond_a_batch_are_locked_in_one_statement_by_value(
    engine: sa.Engine, tenant: UUID
) -> None:
    with _session(engine) as db:
        rows = [_Account(tenant_id=tenant, name="one") for _ in range(1200)]
        db.add_all(rows)
        db.commit()
        rows = db.scalars(sa.select(_Account)).all()
        locked: list[tuple] = []

        def capture(conn, cursor, statement, parameters, context, many) -> None:
            if statement.startswith("SELECT") and " IN (" in statement:
                values = getattr(parameters, "values", lambda: parameters)()
                locked.append(tuple(values))

        sa.event.listen(engine, "before_cursor_execute", capture)
        for row in rows:
            row.visits = 1
        db.flush()
        sa.event.remove(engine, "before_cursor_execute", capture)
        db.rollback()
    assert len(locked) == 1
    assert list(locked[0]) == sorted(locked[0])


class _KeyBase(DeclarativeBase):
    pass


@audited()
class _ByNumber(_KeyBase):
    __tablename__ = "audit_probe_by_number"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    visits: Mapped[int] = mapped_column(default=0)


@audited()
class _ByUuid(_KeyBase):
    __tablename__ = "audit_probe_by_uuid"

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    visits: Mapped[int] = mapped_column(default=0)


@audited()
class _ByPair(_KeyBase):
    __tablename__ = "audit_probe_by_pair"

    part: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    visits: Mapped[int] = mapped_column(default=0)


@pytest.mark.skipif(len(URLS) == 1, reason="needs AUDIT_RECORD_PG_URL")
@pytest.mark.parametrize(
    ("model", "key"),
    [
        (_ByNumber, lambda i: {"id": i}),
        (_ByUuid, lambda i: {"id": uuid4()}),
        (_ByPair, lambda i: {"part": i // 7, "number": i}),
    ],
    ids=["number", "uuid", "pair"],
)
def test_large_saves_beside_large_bulk_writes_never_deadlock(model, key) -> None:
    engine = sa.create_engine(URLS[1])
    tables = [Tenant.__table__, AuditEvent.__table__, DomainSetting.__table__]
    for table in tables:
        table.create(engine)
    _KeyBase.metadata.create_all(engine)
    install_host_application("dotmac_starter_mt")
    try:
        tenant = uuid4()
        with _session(engine) as db:
            db.add(Tenant(id=tenant, slug="probe", name="Probe"))
            db.add_all([model(tenant_id=tenant, **key(i)) for i in range(1500)])
            db.commit()
        failures: list[BaseException] = []

        def save(start: threading.Barrier) -> None:
            with _session(engine) as db:
                rows = db.scalars(sa.select(model)).all()
                for row in rows:
                    row.visits = model.visits + 1
                start.wait(timeout=60)
                db.commit()

        def bulk(start: threading.Barrier) -> None:
            with _session(engine) as db:
                start.wait(timeout=60)
                db.execute(sa.update(model).values(visits=model.visits + 1))
                db.commit()

        def guarded(work, start) -> None:
            try:
                work(start)
            except BaseException as exc:  # collected for the assertion
                failures.append(exc)

        for _ in range(4):
            start = threading.Barrier(2)
            pair = [
                threading.Thread(target=guarded, args=(work, start))
                for work in (save, bulk)
            ]
            for thread in pair:
                thread.start()
            for thread in pair:
                thread.join(timeout=300)
        assert failures == []
    finally:
        clear_host_application()
        _KeyBase.metadata.drop_all(engine)
        for table in reversed(tables):
            table.drop(engine)
        engine.dispose()


def test_a_job_on_a_persons_session_is_not_that_person(
    engine: sa.Engine, tenant: UUID
) -> None:
    signals = SimpleNamespace(task_prerun=_Signal(), task_postrun=_Signal())
    install_celery_job_actor(signals)
    with _session(engine) as db:
        _make(db, tenant)  # the person's request
        db.close()
        with job_actor("nightly"):  # Starter's runner
            _make(db, tenant)
        signals.task_prerun.send(task_id="1", task=SimpleNamespace(name="celery"))
        with pytest.raises(sa.exc.IntegrityError):
            db.add(_Account(tenant_id=tenant, name=None))
            db.commit()
        db.rollback()
        _make(db, tenant)
        signals.task_postrun.send(task_id="1")
    assert sorted(e.actor_label for e in _events(engine)) == [
        "Ada",
        "job: celery",
        "job: nightly",
    ]


def test_hand_written_entries_keep_sensitive_values_out(
    engine: sa.Engine, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = audit_actions.AuditActionRegistry([("probe", "probe.noted")])
    monkeypatch.setattr(audit_actions, "_active_registry", registry)
    changes = [
        {"field": "password", "old": "hunter2", "new": "hunter3"},
        {"field": "name", "new": "seen"},
    ]
    with Session(engine) as db:
        for details in (changes, {"password": "hunter2"}):
            write_audit_event(
                db,
                tenant_id=tenant,
                actor_type="system",
                action="probe.noted",
                entity_type="nobody_declares",
                details={"changes": details},
            )
        db.commit()
    stored = str([e.details for e in _events(engine)])
    assert "hunter" not in stored and "seen" in stored


def test_a_hand_written_line_hides_named_values_at_any_depth(
    engine: sa.Engine, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = audit_actions.AuditActionRegistry([("probe", "probe.noted")])
    monkeypatch.setattr(audit_actions, "_active_registry", registry)
    with Session(engine) as db:
        write_audit_event(
            db,
            tenant_id=tenant,
            actor_type="system",
            action="probe.noted",
            entity_type="nobody_declares",
            details={
                "password": "hunter1",
                "request": {"body": [{"apiKey": "hunter2", "x-api-key": "hunter3"}]},
                "rows": [{"field": "password", "new": "hunter4"}],
                "account": {"credentials": {"value": "hunter5"}, "name": "seen"},
                "changes": {"profile": {"date_of_birth": "hunter6"}},
                "password_changed": True,
            },
        )
        db.commit()
    stored = _events(engine)[0].details
    assert "hunter" not in str(stored)
    assert stored["password"] == "•••"
    assert stored["account"]["name"] == "seen"
    assert stored["password_changed"] is True


def _noted(
    engine: sa.Engine,
    tenant: UUID,
    monkeypatch: pytest.MonkeyPatch,
    details: dict[str, object],
) -> dict[str, object]:
    registry = audit_actions.AuditActionRegistry([("probe", "probe.noted")])
    monkeypatch.setattr(audit_actions, "_active_registry", registry)
    with Session(engine) as db:
        write_audit_event(
            db,
            tenant_id=tenant,
            actor_type="system",
            action="probe.noted",
            entity_type="nobody_declares",
            details=details,
        )
        db.commit()
    return _events(engine)[-1].details


def test_a_credentials_reference_is_stored_and_identity_numbers_are_not(
    engine: sa.Engine, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = {"credential_id": "c-1", "credential_version": 2}
    stored = _noted(
        engine, tenant, monkeypatch, {**said, "tax_id": "t-1", "national_id": "n-1"}
    )
    assert stored == {**said, "tax_id": "•••", "national_id": "•••"}


def test_one_field_entry_that_is_the_whole_line_is_kept_private(
    engine: sa.Engine, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = {"field": "password", "old": "hunter1", "new": "hunter2"}
    stored = _noted(engine, tenant, monkeypatch, line)
    assert stored == {"field": "password", "private": True}


def test_an_empty_private_value_stays_empty(
    engine: sa.Engine, tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _noted(engine, tenant, monkeypatch, {"bvn": "", "nuban": "1234567890"})
    assert stored == {"bvn": "", "nuban": "•••"}
