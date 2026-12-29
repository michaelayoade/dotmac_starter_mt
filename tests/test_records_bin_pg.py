"""The recycle bin on PostgreSQL, signed in as ``app_user``.

The database is composed from the real migrations; the probe tables get their
marks and policy from the shared migration helper. SQLite cannot prove any of
this: it has no row policies.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar

import pytest
from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.jobs import JobCatalogue, arm
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.models import JobState
from dotmac_durable_timers.runner import JobRunner
from dotmac_files import versions_dir as files_versions
from dotmac_kernel import point_calls
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.messaging.relay import RelayPolicy
from dotmac_kernel.migrations.recycle_bin import (
    add_deletion_marks,
    add_follow_policy,
    declare_removal,
)
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.recycle_bin import (
    BinMarked,
    ChildTable,
    DeletePreview,
    PreviewLine,
    RecordTypeError,
    RecordTypeSpec,
    RestoreConflict,
    deleted_visible,
    lock_live,
    mark_deleted,
    marked_rows,
    require_hiding,
    restore_marked,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.source_applications import install_host_application
from dotmac_records import (
    HoldCaseDefinition,
    HoldTargetDefinition,
    declare_record,
    open_hold_case,
    place_hold,
    versions_dir,
    web,
)
from dotmac_records import bin as recycle
from dotmac_records.manifest import module as records_module
from dotmac_records.models import BinEntry
from jinja2 import (
    ChoiceLoader,
    DictLoader,
    Environment,
    FileSystemLoader,
    PackageLoader,
    PrefixLoader,
)
from sqlalchemy import (
    ForeignKey,
    String,
    create_engine,
    event,
    exists,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    selectinload,
)
from sqlalchemy.orm.exc import StaleDataError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from tests.test_durable_timers_isolation import (
    KERNEL_VERSIONS,
    REPO_ROOT,
    TIMER_VERSIONS,
    _make_tenant,
    _superuser_url,
    _url_for,
)
from tests.test_durable_timers_runner_pg import _work
from tests.unit.test_records_lifecycle import _declaration, _seed_policy

ASSEMBLY_VERSIONS = REPO_ROOT / "alembic/versions"


class _Health:
    def job_dead_lettered(self, dead_letter) -> None:
        raise AssertionError(dead_letter)


# The database stamps bin dates itself, so the tests' clock is the real one.
NOW = datetime.now(UTC).replace(microsecond=0)
ACTOR = uuid.uuid4()
CODE = "binprobe.contact"
NOTE_CODE = "binprobe.note"


class Base(DeclarativeBase):
    pass


class Contact(BinMarked, Base):
    __tablename__ = "rb_contacts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column()
    email: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[list[Note]] = relationship(viewonly=True)


class Note(BinMarked, Base):
    __tablename__ = "rb_notes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column()
    contact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rb_contacts.id"), index=True
    )
    body: Mapped[str | None] = mapped_column(String(200))
    parent: Mapped[Contact] = relationship(viewonly=True)


class Copy(Base):
    __tablename__ = "rb_copies"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column()


class Handler:
    fail_remove: ClassVar[set] = set()
    refuse = False
    files: ClassVar[dict] = {}

    def parts(self, db, scope, record_id):
        return self.files.get(record_id, ())

    def find(self, db, scope, query):
        return ()

    def export(self, db, scope, record_id):
        return {}

    def preview(self, db, scope, record_id):
        if self.refuse:
            return DeletePreview(refused="It is posted.")
        notes = db.scalar(
            select(func.count()).select_from(Note).where(Note.contact_id == record_id)
        )
        return DeletePreview(goes=(PreviewLine("Notes", notes or 0),))

    def delete(self, db, scope, record_id, entry_id, now):
        mark_deleted(
            db, scope, Contact, Contact.id == record_id, entry_id=entry_id, now=now
        )

    def restore(self, db, scope, entry_id):
        restore_marked(db, scope, entry_id, Contact)

    def remove(self, db, scope, entry_id):
        for row in db.scalars(marked_rows(scope, Contact, entry_id)).all():
            row.email = None
            # By parent, so a note added after the delete keeps no text.
            db.execute(update(Note).where(Note.contact_id == row.id).values(body=None))
        db.flush()
        if entry_id in self.fail_remove:
            raise RuntimeError("removal broke halfway")


class NoteHandler(Handler):
    """A note can also be deleted by itself, as a record of its own."""

    def parts(self, db, scope, record_id):
        return ()

    def preview(self, db, scope, record_id):
        return DeletePreview()

    def delete(self, db, scope, record_id, entry_id, now):
        mark_deleted(db, scope, Note, Note.id == record_id, entry_id=entry_id, now=now)

    def restore(self, db, scope, entry_id):
        for note in db.scalars(marked_rows(scope, Note, entry_id)).all():
            if not lock_live(db, scope, Contact, note.contact_id):
                raise RestoreConflict(reason="the contact it belongs to is in the bin")
        restore_marked(db, scope, entry_id, Note)


HANDLER = Handler()
NOTES = NoteHandler()
SPEC = RecordTypeSpec(
    CODE,
    "Contact",
    f"{__name__}:HANDLER",
    (f"{__name__}:Contact",),
    children=(ChildTable(f"{__name__}:Note", "contact_id"),),
)
NOTE_SPEC = RecordTypeSpec(
    NOTE_CODE, "Note", f"{__name__}:NOTES", (f"{__name__}:Note",)
)
NEEDED: set[uuid.UUID] = set()


def needed(db, scope, record_ids) -> str | None:
    return "still in use" if NEEDED & set(record_ids) else None


PROBE = ModuleManifest(
    code="binprobe",
    version="0.1.0",
    contract_version=2,
    dependencies=("records",),
    contributions=(
        Contribution(recycle.RECORD_TYPE_POINT, SPEC),
        Contribution(recycle.RECORD_TYPE_POINT, NOTE_SPEC),
        Contribution(
            recycle.REFERENCE_POINT,
            recycle.RecordReference("binprobe.needed", CODE, f"{__name__}:needed"),
        ),
    ),
)

_PROBE_DDL = (
    "CREATE TABLE public.rb_contacts (id uuid PRIMARY KEY, tenant_id uuid NOT NULL,"
    " email varchar(200))",
    "CREATE TABLE public.rb_notes (id uuid PRIMARY KEY, tenant_id uuid NOT NULL,"
    " contact_id uuid NOT NULL REFERENCES public.rb_contacts (id),"
    " body varchar(200))",
    "CREATE TABLE public.rb_copies (id uuid PRIMARY KEY, tenant_id uuid NOT NULL)",
)


def _build_probe_tables(admin_url: str) -> None:
    engine = create_engine(admin_url)
    with engine.begin() as connection:
        for statement in _PROBE_DDL:
            connection.execute(text(statement))
        for table in ("rb_contacts", "rb_notes", "rb_copies"):
            connection.execute(
                text(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
            )
            connection.execute(
                text(
                    f"CREATE POLICY {table}_tenant ON public.{table} USING "
                    "(tenant_id = public.app_current_tenant_id()) WITH CHECK "
                    "(tenant_id = public.app_current_tenant_id())"
                )
            )
            connection.execute(
                text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} "
                    "TO app_user"
                )
            )
        with Operations.context(MigrationContext.configure(connection)):
            add_deletion_marks("rb_contacts", schema="public")
            add_deletion_marks("rb_notes", schema="public")
            add_follow_policy(
                "rb_notes", schema="public", column="contact_id", parent="rb_contacts"
            )
        with Operations.context(MigrationContext.configure(connection)):
            declare_removal(
                "rb_contacts", schema="public", children=(("rb_notes", "contact_id"),)
            )
            declare_removal("rb_notes", schema="public")
        connection.execute(
            text(
                "CREATE UNIQUE INDEX uq_rb_contacts_email ON public.rb_contacts "
                "(tenant_id, email) WHERE deleted_at IS NULL"
            )
        )
    engine.dispose()


@pytest.fixture(scope="module")
def database() -> Iterator[dict[str, str]]:
    superuser = _superuser_url()
    name = f"bin_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in (
            "app_user",
            "platform_api",
            "outbox_dispatcher",
            "platform_outbox_dispatcher",
        ):
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        from alembic import command
        from alembic.config import Config

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {TIMER_VERSIONS} "
            f"{versions_dir()} {files_versions()}",
        )
        config.attributes["module_plane_selections"] = (
            ModulePlaneSelection(module="durable_timers", planes=(ModulePlane.TENANT,)),
            ModulePlaneSelection(module="files", planes=(ModulePlane.TENANT,)),
        )
        admin = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(config, "heads")
        _build_probe_tables(admin)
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


@pytest.fixture(autouse=True)
def _installed(kept_catalogues: None) -> None:
    modules = [records_module, PROBE, timers_module]
    install_audit_actions(AuditActionRegistry.from_manifests(modules))
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests([timers_module]))
    install_host_application("dotmac_starter_mt")
    install_contributions(ContributionRegistry([records_module, PROBE]))
    HANDLER.fail_remove, HANDLER.refuse = set(), False
    HANDLER.files.clear()


@pytest.fixture(autouse=True)
def _bin_words_hold() -> Iterator[None]:
    """No handler did what the words of `records.record_type` don't say."""
    yield
    assert not [x for x in point_calls.listed() if x[0] == recycle.RECORD_TYPE_POINT]


@pytest.fixture
def tenant(database) -> uuid.UUID:
    return _make_tenant(database["admin"])


def _tenant_engine(url: str, tenant_id: uuid.UUID):
    """Every connection carries the tenant, set outside any transaction so a
    rollback cannot take it away."""
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def _set_tenant(connection, _record) -> None:
        connection.autocommit = True
        connection.execute(
            "SELECT set_config('app.current_tenant', %s, false)", (str(tenant_id),)
        )
        connection.autocommit = False

    return engine


@pytest.fixture
def engine(database, tenant):
    engine = _tenant_engine(database["app"], tenant)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def _contact(db, tenant, email="ada@example.com", notes=0) -> uuid.UUID:
    row = Contact(tenant_id=tenant, email=email)
    db.add(row)
    db.flush()
    for number in range(notes):
        db.add(Note(tenant_id=tenant, contact_id=row.id, body=f"note {number}"))
    db.flush()
    return row.id


def _age(database, db, tenant) -> None:
    """Make every entry of the tenant due. Only the owner can."""
    db.commit()
    engine = create_engine(database["owner"])
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE mod_records.bin_entries SET remove_after = "
                "remove_after - interval '40 days' WHERE tenant_id = :t"
            ),
            {"t": tenant},
        )
    engine.dispose()


def _delete(db, tenant, record_id, now=NOW, code=CODE) -> recycle.Deletion:
    return recycle.delete_record(
        db,
        tenant_id=tenant,
        code=code,
        record_id=record_id,
        actor_id=ACTOR,
        now=now,
    )


def _restore(db, tenant, entry_id) -> None:
    recycle.restore_entry(db, tenant_id=tenant, entry_id=entry_id, actor_id=ACTOR)


def _emails(db, tenant) -> list:
    return list(db.scalars(select(Contact.email).where(Contact.tenant_id == tenant)))


def _entries(db, tenant) -> int:
    return recycle.list_entries(db, tenant_id=tenant, offset=0, limit=50)[1]


def _audit(db, tenant) -> list:
    return sorted(
        (event.action, event.details["count"])
        for event in db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant,
                AuditEvent.action != recycle.SETTINGS_ACTION,
            )
        )
    )


def _settings(db, tenant, *, can_delete=True, days=30, code=CODE) -> None:
    recycle.set_type_setting(
        db,
        tenant_id=tenant,
        code=code,
        can_delete=can_delete,
        days=days,
        actor_id=ACTOR,
    )


def _rows(db, statement) -> int:
    return len(db.execute(statement).all())


def _hold_a_declared_record(db, tenant, source_id: str) -> None:
    """Declare a record of the item and hold it, with records' own commands."""
    series, schedule, actor = _seed_policy(db, tenant)
    command = _declaration(series, schedule, actor)
    record = declare_record(
        db,
        tenant_id=tenant,
        command=replace(command, source=replace(command.source, source_id=source_id)),
    )
    case = open_hold_case(
        db,
        tenant_id=tenant,
        command=HoldCaseDefinition(
            case_code=f"LIT-{uuid.uuid4().hex[:6]}",
            authority="Court",
            reason="Pending matter",
            responsible_officer=actor,
            review_at=NOW + timedelta(days=60),
        ),
        recorded_at=NOW,
    )
    place_hold(
        db,
        tenant_id=tenant,
        case_id=case.id,
        command=HoldTargetDefinition(record_id=record.id),
        actor_id=actor,
        recorded_at=NOW,
    )


# -- every way of reading and writing -----------------------------------------


def test_no_statement_shows_or_changes_a_deleted_row(db, engine, tenant) -> None:
    record = _contact(db, tenant, notes=1)
    live = _contact(db, tenant, "live@example.com")
    db.commit()
    with Session(engine) as other, Session(engine, expire_on_commit=False) as stale:
        assert other.get(Contact, record) is not None
        other.commit()
        editing = stale.get(Contact, record)
        stale.commit()
        _delete(db, tenant, record)
        db.commit()

        assert other.get(Contact, record) is None
        editing.email = "written-after@example.com"
        with pytest.raises(StaleDataError):
            stale.commit()

    mine = Contact.id == record
    notes = Note.contact_id == record
    assert _rows(db, select(Contact).where(mine)) == 0
    assert db.scalar(select(func.count()).select_from(Contact).where(mine)) == 0
    assert db.scalar(select(exists().where(mine))) is False
    assert _rows(db, select(Note).where(notes)) == 0
    assert _rows(db, select(Note).where(Note.parent.has(mine))) == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        with db.begin_nested():
            db.add(Note(tenant_id=tenant, contact_id=record, body="late"))
    assert db.execute(update(Note).where(notes).values(body="x")).rowcount == 0
    assert _rows(db, select(Contact).options(selectinload(Contact.notes))) == 1
    assert db.get(Contact, record) is None
    assert _rows(db, select(Contact.__table__).where(mine)) == 0
    assert db.connection().execute(select(Contact).where(mine)).all() == []
    raw = text("SELECT * FROM public.rb_contacts WHERE id = :id").bindparams(id=record)
    assert _rows(db, raw) == 0
    assert db.scalars(select(Contact).from_statement(raw)).all() == []
    db.execute(
        insert(Copy).from_select(
            ["id", "tenant_id"], select(Contact.id, Contact.tenant_id)
        )
    )
    assert db.scalars(select(Copy.id)).all() == [live]
    assert db.execute(update(Contact).where(mine).values(email="x")).rowcount == 0
    with pytest.raises(StaleDataError):
        db.execute(update(Contact), [{"id": record, "email": "bulk@example.com"}])
    db.rollback()
    _restore(db, tenant, db.scalar(select(BinEntry.id)))
    assert sorted(_emails(db, tenant)) == ["ada@example.com", "live@example.com"]


def test_the_policy_closes_again_after_success_and_error(db, tenant) -> None:
    record = _contact(db, tenant)
    setting = text("SELECT coalesce(current_setting('app.show_deleted', true), '')")
    _delete(db, tenant, record)
    assert db.scalar(setting) == "" and _emails(db, tenant) == []
    with pytest.raises(RuntimeError):
        with deleted_visible(db):
            assert _emails(db, tenant) == ["ada@example.com"]
            raise RuntimeError("code error")
    assert db.scalar(setting) == "" and _emails(db, tenant) == []
    with pytest.raises(DBAPIError):
        with deleted_visible(db):
            db.execute(text("SELECT 1/0"))
    assert db.scalar(setting) == "" and _emails(db, tenant) == []
    db.commit()
    assert db.scalar(setting) == ""


def test_helpers_for_deleted_rows_work_only_inside_the_bin(db, tenant) -> None:
    scope = TenantScope(tenant)
    with pytest.raises(RecordTypeError):
        restore_marked(db, scope, uuid.uuid4(), Contact)
    with pytest.raises(RecordTypeError):
        mark_deleted(db, scope, Contact, entry_id=uuid.uuid4(), now=NOW)


def test_lists_already_loaded_drop_what_was_deleted(db, tenant) -> None:
    record = _contact(db, tenant, notes=2)
    contact = db.get(Contact, record)
    assert len(contact.notes) == 2
    _delete(db, tenant, contact.notes[0].id, code=NOTE_CODE)
    assert len(contact.notes) == 1


# -- the database must really hide --------------------------------------------


def test_the_bin_refuses_a_database_that_would_not_hide(database, db, tenant) -> None:
    require_hiding(db, [Contact, Note])
    with pytest.raises(RecordTypeError, match="no deletion marks"):
        require_hiding(db, [Copy])
    db.rollback()
    admin = create_engine(database["admin"])
    with Session(admin) as bypassing:
        with pytest.raises(RecordTypeError, match="bypasses row security"):
            require_hiding(bypassing)
    with admin.begin() as connection:
        connection.execute(text("DROP POLICY rb_notes_hide_deleted ON public.rb_notes"))
    try:
        with pytest.raises(RecordTypeError, match="public.rb_notes"):
            _delete(db, tenant, uuid.uuid4())
    finally:
        db.rollback()
        with admin.begin() as connection:
            connection.execute(
                text(
                    "CREATE POLICY rb_notes_hide_deleted ON public.rb_notes AS "
                    "RESTRICTIVE USING (deleted_at IS NULL OR "
                    "current_setting('app.show_deleted', true) = 'on')"
                )
            )
        admin.dispose()
    require_hiding(db)


def test_the_helper_refuses_a_table_without_row_security(database) -> None:
    admin = create_engine(database["admin"])
    with admin.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("CREATE TABLE public.rb_open (id uuid)"))
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(DBAPIError, match="has no row security"):
                add_deletion_marks("rb_open", schema="public")
        transaction.rollback()
    admin.dispose()


# -- all or nothing ------------------------------------------------------------


def test_a_restore_that_clashes_halfway_brings_nothing_back(db, tenant) -> None:
    """Two calls, as two modules would make: the first must not survive."""
    scope = TenantScope(tenant)
    other = _contact(db, tenant, "other@example.com", notes=1)
    note = db.scalar(select(Note.id).where(Note.contact_id == other))
    record = _contact(db, tenant)
    entry = uuid.uuid4()
    with deleted_visible(db):
        mark_deleted(db, scope, Note, Note.id == note, entry_id=entry, now=NOW)
        mark_deleted(db, scope, Contact, Contact.id == record, entry_id=entry, now=NOW)
    _contact(db, tenant)  # takes the freed email
    with pytest.raises(RestoreConflict):
        with deleted_visible(db):
            restore_marked(db, scope, entry, Note)
            restore_marked(db, scope, entry, Contact)
    db.commit()
    assert db.get(Note, note) is None and db.get(Contact, record) is None


def test_a_delete_of_several_that_fails_halfway_changes_nothing(db, tenant) -> None:
    first = _contact(db, tenant)
    with pytest.raises(recycle.BinNotFound):
        with db.begin_nested():
            _delete(db, tenant, first)
            _delete(db, tenant, uuid.uuid4())
    assert _emails(db, tenant) == ["ada@example.com"] and _entries(db, tenant) == 0


def test_a_delete_waits_for_a_child_being_added(engine, db, tenant) -> None:
    record = _contact(db, tenant)
    db.commit()
    db.add(Note(tenant_id=tenant, contact_id=record, body="in flight"))
    db.flush()
    with Session(engine) as deleter:
        deleter.execute(text("SET LOCAL lock_timeout = '300ms'"))
        with pytest.raises(DBAPIError, match="lock timeout"):
            _delete(deleter, tenant, record)
    db.commit()
    done = _delete(db, tenant, record)
    assert db.get(BinEntry, done.entry_id).item_count == 2


def test_a_child_is_not_restored_under_a_deleted_parent(db, tenant) -> None:
    record = _contact(db, tenant, notes=1)
    note = db.scalar(select(Note.id).where(Note.contact_id == record))
    early = _delete(db, tenant, note, code=NOTE_CODE)
    parent = _delete(db, tenant, record)
    with pytest.raises(RestoreConflict, match="in the bin"):
        _restore(db, tenant, early.entry_id)
    assert db.get(Note, note) is None
    _restore(db, tenant, parent.entry_id)
    assert db.get(Note, note) is None  # deleted on its own beforehand
    _restore(db, tenant, early.entry_id)
    assert db.get(Note, note) is not None


# -- the commands -------------------------------------------------------------


def test_delete_then_restore(db, tenant) -> None:
    record = _contact(db, tenant, notes=2)
    done = _delete(db, tenant, record)
    assert not done.removed and _emails(db, tenant) == []
    entry = db.get(BinEntry, done.entry_id)
    assert entry.item_count == 3
    assert entry.remove_after - entry.deleted_at == timedelta(days=30)
    _restore(db, tenant, done.entry_id)
    assert _emails(db, tenant) == ["ada@example.com"] and _entries(db, tenant) == 0
    assert _audit(db, tenant) == [
        ("records.bin.delete", 3),
        ("records.bin.restore", 3),
    ]


def test_deleting_frees_an_email_and_restoring_refuses_a_clash(db, tenant) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    _contact(db, tenant)
    with pytest.raises(RestoreConflict) as clash:
        _restore(db, tenant, done.entry_id)
    assert clash.value.constraint == "uq_rb_contacts_email"
    assert _emails(db, tenant) == ["ada@example.com"] and _entries(db, tenant) == 1
    assert _audit(db, tenant) == [("records.bin.delete", 1)]


def test_refusals_change_nothing(db, tenant) -> None:
    record = _contact(db, tenant)
    HANDLER.refuse = True
    with pytest.raises(recycle.BinRefused):
        _delete(db, tenant, record)
    HANDLER.refuse = False
    _settings(db, tenant, can_delete=False)
    with pytest.raises(recycle.BinSwitchedOff):
        _delete(db, tenant, record)
    assert _emails(db, tenant) == ["ada@example.com"] and _entries(db, tenant) == 0
    with pytest.raises(recycle.BinUnknownType):
        recycle.type_setting(db, tenant_id=tenant, code="ghost.record")
    with pytest.raises(recycle.BinError):
        _settings(db, tenant, days=4000)


def test_another_organisation_cannot_reach_an_entry(database, db, tenant) -> None:
    record = _contact(db, tenant)
    done = _delete(db, tenant, record)
    db.commit()
    other = _make_tenant(database["admin"])
    stranger_engine = _tenant_engine(database["app"], other)
    with Session(stranger_engine) as stranger:
        for name in (tenant, other):
            with pytest.raises(recycle.BinNotFound):
                _restore(stranger, name, done.entry_id)
            with pytest.raises(recycle.BinNotFound):
                recycle.remove_now(
                    stranger, tenant_id=name, entry_id=done.entry_id, actor_id=ACTOR
                )
        with pytest.raises(recycle.BinNotFound):
            _delete(stranger, other, record)
        with deleted_visible(stranger):
            assert stranger.scalars(select(Contact.id)).all() == []
    stranger_engine.dispose()
    assert _entries(db, tenant) == 1


def test_removal_waits_for_the_date_fixed_at_delete(database, db, tenant) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    _settings(db, tenant, days=0)
    before = NOW + timedelta(days=29)
    assert recycle.remove_due(db, tenant_id=tenant, now=before).removed == 0
    _age(database, db, tenant)
    run = recycle.remove_due(db, tenant_id=tenant, now=NOW + timedelta(days=30))
    assert run.removed == 1 and _entries(db, tenant) == 0
    with pytest.raises(recycle.BinNotFound):
        _restore(db, tenant, done.entry_id)


def test_a_removed_record_cannot_be_brought_back(db, tenant) -> None:
    record = _contact(db, tenant, notes=1)
    done = _delete(db, tenant, record)
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)
    with deleted_visible(db):
        assert restore_marked(db, TenantScope(tenant), done.entry_id, Contact) == 0
        assert db.get(Contact, record) is None
        assert db.scalars(select(Note.id)).all() == []


def test_a_module_that_still_needs_a_record_keeps_it(db, tenant) -> None:
    record = _contact(db, tenant, notes=1)
    done = _delete(db, tenant, record)
    NEEDED.add(record)
    try:
        with pytest.raises(recycle.BinHeld, match="still in use"):
            recycle.remove_now(
                db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR
            )
        run = recycle.remove_due(db, tenant_id=tenant, now=NOW + timedelta(days=31))
        assert (run.removed, run.held) == (0, 1)
    finally:
        NEEDED.clear()
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)


def test_nothing_is_removed_after_a_restore(db, tenant) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    _restore(db, tenant, done.entry_id)
    assert (
        recycle.remove_due(db, tenant_id=tenant, now=NOW + timedelta(days=99))
        == recycle.RemovalRun()
    )
    with pytest.raises(recycle.BinNotFound):
        recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)
    assert _emails(db, tenant) == ["ada@example.com"]


def test_one_failed_removal_stays_and_does_not_stop_the_others(
    database, db, tenant
) -> None:
    bad = _delete(db, tenant, _contact(db, tenant, "bad@example.com"))
    _delete(db, tenant, _contact(db, tenant, "good@example.com"))
    HANDLER.fail_remove = {bad.entry_id}
    _age(database, db, tenant)
    run = recycle.remove_due(db, tenant_id=tenant, now=NOW + timedelta(days=31))
    assert (run.removed, run.failed) == (1, 1) and _entries(db, tenant) == 1
    with deleted_visible(db):
        kept = db.scalars(marked_rows(TenantScope(tenant), Contact, bad.entry_id)).one()
        assert kept.email == "bad@example.com"  # the half-done removal was undone


def test_an_older_settings_form_is_refused(db, tenant) -> None:
    default = recycle.type_setting(db, tenant_id=tenant, code=CODE)
    older = recycle.setting_stamp(default.can_delete, default.days)
    older_limit = recycle.limit_stamp(recycle.removal_limit(db, tenant_id=tenant))
    _settings(db, tenant, days=7)
    recycle.set_removal_limit(db, tenant_id=tenant, limit=3, actor_id=ACTOR)

    with pytest.raises(ConflictError):
        recycle.set_type_setting(
            db,
            tenant_id=tenant,
            code=CODE,
            can_delete=False,
            days=1,
            actor_id=ACTOR,
            seen=older,
        )
    with pytest.raises(ConflictError):
        recycle.set_removal_limit(
            db, tenant_id=tenant, limit=9, actor_id=ACTOR, seen=older_limit
        )

    assert recycle.type_setting(db, tenant_id=tenant, code=CODE).days == 7
    assert recycle.removal_limit(db, tenant_id=tenant) == 3


def test_zero_days_removes_at_once(db, tenant) -> None:
    _settings(db, tenant, days=0)
    assert _delete(db, tenant, _contact(db, tenant)).removed
    assert _entries(db, tenant) == 0


def test_a_disabled_module_keeps_its_entries(db, tenant) -> None:
    _delete(db, tenant, _contact(db, tenant))
    install_contributions(ContributionRegistry([records_module, PROBE]), {"binprobe"})
    run = recycle.remove_due(db, tenant_id=tenant, now=NOW + timedelta(days=31))
    assert run.unavailable == 1 and _entries(db, tenant) == 1


def test_the_daily_job_removes_what_is_due(database, db, engine, tenant) -> None:
    """Armed, claimed, queued as a run, run by the supervisor, recorded."""
    _delete(db, tenant, _contact(db, tenant), now=NOW - timedelta(days=400))
    recycle.set_removal_limit(db, tenant_id=tenant, limit=1, actor_id=ACTOR)
    _delete(
        db,
        tenant,
        _contact(db, tenant, "second@example.com"),
        now=NOW - timedelta(days=300),
    )
    db.commit()
    registry = ModuleRegistry([records_module, timers_module])
    _age(database, db, tenant)
    catalogue = JobCatalogue.from_registry(registry)
    entry = catalogue.get("records", "bin_remove_due")
    assert entry is not None and not entry.spec.pausable
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    dispatcher = DatabaseRuntime.from_urls(database_url=database["dispatcher"])
    with runtime.tenant_session(tenant) as session:
        arm(
            session,
            tenant_id=tenant,
            entry=entry,
            now=NOW,
            due_at=NOW - timedelta(minutes=1),
        )
    runner = JobRunner(
        catalogue=catalogue,
        transport=JobDispatchTransport(
            catalogue=catalogue, health=_Health(), clock=lambda: NOW
        ),
        dispatcher_session_factory=dispatcher.session_factory,
        tenant_runtime=runtime,
        worker_id="bin-runner",
        clock=lambda: NOW,
        policy=RelayPolicy(batch_size=10),
    )
    try:
        # The wake-up only queues the run; the supervisor runs it.
        assert runner.drain_once() == 1
        assert (
            _work(
                SimpleNamespace(
                    tenant=runtime,
                    dispatcher=dispatcher,
                    catalogue=catalogue,
                    sink=_Health(),
                    die=0,
                )
            )
            == 1
        )
        with runtime.tenant_session(tenant) as session:
            state = session.scalar(
                select(JobState).where(JobState.job_code == "bin_remove_due")
            )
            assert (state.last_outcome, state.last_detail) == (
                "ok",
                "removed 1, held 0, failed 0, unavailable 0",
            )
            assert _entries(session, tenant) == 1
    finally:
        for opened in (runtime, dispatcher):
            opened.engine.dispose()
            opened.platform_engine.dispose()


def test_a_run_stops_at_its_limit_and_skips_what_it_cannot(
    database, db, tenant
) -> None:
    held_record = _contact(db, tenant, "held@example.com")
    _hold_a_declared_record(db, tenant, str(held_record))
    _delete(db, tenant, held_record)
    db.commit()  # the database stamps the time of each transaction
    for number in range(3):
        _delete(db, tenant, _contact(db, tenant, f"{number}@example.com"))
    _age(database, db, tenant)
    later = NOW + timedelta(days=31)
    run = recycle.remove_due(db, tenant_id=tenant, now=later, limit=2)
    assert (run.removed, run.held) == (2, 1) and _entries(db, tenant) == 2
    assert recycle.removal_limit(db, tenant_id=tenant) == 100
    with pytest.raises(recycle.BinError):
        recycle.set_removal_limit(db, tenant_id=tenant, limit=0, actor_id=ACTOR)


@pytest.mark.parametrize(
    "form", ["{id}", "{upper}", "contact:{id}", "note/{hex}", "urn:x:{id}:part:2"]
)
@pytest.mark.parametrize("part", ["record", "child", "file"])
def test_a_hold_on_any_part_keeps_the_record(db, tenant, part, form) -> None:
    """The real hold tables, through records' own commands."""
    record = _contact(db, tenant, notes=1)
    note = db.scalar(select(Note.id).where(Note.contact_id == record))
    HANDLER.files[record] = (uuid.uuid4(),)
    target = {"record": record, "child": note, "file": HANDLER.files[record][0]}[part]
    _hold_a_declared_record(
        db,
        tenant,
        form.format(id=target, upper=str(target).upper(), hex=target.hex),
    )
    done = _delete(db, tenant, record)
    later = NOW + timedelta(days=31)
    assert recycle.remove_due(db, tenant_id=tenant, now=later).held == 1
    with pytest.raises(recycle.BinHeld):
        recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)
    assert recycle.held_entries(db, [db.get(BinEntry, done.entry_id)]) == {
        done.entry_id
    }
    with deleted_visible(db):
        assert db.get(Note, note).body == "note 0"
    _restore(db, tenant, done.entry_id)


def test_a_hold_is_found_among_very_many_parts(db, tenant) -> None:
    record = uuid.uuid4()
    _hold_a_declared_record(db, tenant, f"file:{record}")
    many = [uuid.uuid4() for _ in range(5000)]
    assert recycle.held(db, tenant_id=tenant, ids=[*many, record])
    assert not recycle.held(db, tenant_id=tenant, ids=many)


def test_a_hold_on_something_else_keeps_nothing(database, db, tenant) -> None:
    _hold_a_declared_record(db, tenant, f"contact:{uuid.uuid4()}")
    _delete(db, tenant, _contact(db, tenant, notes=1))
    _age(database, db, tenant)
    later = NOW + timedelta(days=31)
    assert recycle.remove_due(db, tenant_id=tenant, now=later).removed == 1


def test_zero_days_still_waits_for_a_hold_on_a_child(db, tenant) -> None:
    record = _contact(db, tenant, notes=1)
    note = db.scalar(select(Note.id).where(Note.contact_id == record))
    _hold_a_declared_record(db, tenant, f"note:{note}")
    _settings(db, tenant, days=0)
    assert not _delete(db, tenant, record).removed


def test_a_child_table_must_follow_its_parent(database, db, tenant) -> None:
    follows = [(Contact, Note, "contact_id")]
    require_hiding(db, follows=follows)
    db.rollback()
    name = "rb_notes_follows_contact_id"
    right = (
        "EXISTS (SELECT 1 FROM public.rb_contacts p WHERE p.tenant_id = "
        "rb_notes.tenant_id AND p.id = rb_notes.contact_id)"
    )
    admin = create_engine(database["admin"])

    def policy(statement: str | None) -> None:
        with admin.begin() as connection:
            connection.execute(text(f"DROP POLICY IF EXISTS {name} ON public.rb_notes"))
            if statement:
                connection.execute(
                    text(f"CREATE POLICY {name} ON public.rb_notes {statement}")
                )

    try:
        for wrong in (None, f"USING ({right})", "AS RESTRICTIVE USING (true)"):
            policy(wrong)
            with pytest.raises(RecordTypeError, match="do not follow"):
                _delete(db, tenant, uuid.uuid4())
            db.rollback()
    finally:
        policy(f"AS RESTRICTIVE USING ({right})")
        admin.dispose()
    require_hiding(db, follows=follows)


def test_setting_the_tenant_closes_a_setting_left_open(database, tenant) -> None:
    """A session-wide setting outlives its transaction on a pooled connection."""
    runtime = DatabaseRuntime(
        engine=create_engine(database["app"], pool_size=1, max_overflow=0)
    )
    probe = text("SELECT coalesce(current_setting('app.show_deleted', true), '')")

    def leak() -> None:
        with runtime.engine.begin() as connection:
            connection.execute(text("SELECT set_config('app.show_deleted','on',false)"))

    try:
        leak()
        for session in runtime.request_session(tenant):
            assert session.scalar(probe) == ""
            session.commit()
            assert session.scalar(probe) == ""
        leak()
        with runtime.tenant_session(tenant) as session:
            assert session.scalar(probe) == ""
            session.commit()
            assert session.scalar(probe) == ""
            with deleted_visible(session):
                with session.begin_nested():
                    assert session.scalar(probe) == "on"
        leak()
        with Session(runtime.engine) as session, runtime.tenant_scope(session, tenant):
            assert session.scalar(probe) == ""
            with deleted_visible(session):
                with session.begin_nested():
                    assert session.scalar(probe) == "on"
    finally:
        runtime.engine.dispose()


def test_restore_and_removal_at_once_have_one_result(engine, db, tenant) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    db.commit()
    with Session(engine) as restorer, Session(engine) as remover:
        _restore(restorer, tenant, done.entry_id)  # holds the row lock
        later = NOW + timedelta(days=31)
        assert recycle.remove_due(remover, tenant_id=tenant, now=later).removed == 0
        remover.rollback()
        restorer.commit()
        assert recycle.remove_due(remover, tenant_id=tenant, now=later).removed == 0
        assert _emails(remover, tenant) == ["ada@example.com"]


def test_a_hold_blocks_removal_but_not_restore(db, tenant, monkeypatch) -> None:
    record = _contact(db, tenant)
    assert recycle.held(db, tenant_id=tenant, ids=[record]) is False
    monkeypatch.setattr(recycle, "held", lambda _db, **kw: True)
    recycle.set_type_setting(
        db, tenant_id=tenant, code=CODE, can_delete=True, days=0, actor_id=ACTOR
    )
    done = _delete(db, tenant, record)
    assert not done.removed
    with pytest.raises(recycle.BinHeld):
        recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)
    later = NOW + timedelta(days=1)
    assert recycle.remove_due(db, tenant_id=tenant, now=later).held == 1
    recycle.restore_entry(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=ACTOR)
    assert _emails(db, tenant) == ["ada@example.com"]


@pytest.mark.parametrize(
    "snapshot",
    [{"about": [str(uuid.uuid4())]}, {"about": "everything"}, None],
    ids=["a person", "everything", "names nothing"],
)
def test_the_database_refuses_under_a_hold_on_a_person_or_on_all(
    database, db, tenant, snapshot
) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    case = open_hold_case(
        db,
        tenant_id=tenant,
        command=HoldCaseDefinition(
            case_code=f"LIT-{uuid.uuid4().hex[:6]}",
            authority="Court",
            reason="Pending matter",
            responsible_officer=ACTOR,
            review_at=NOW + timedelta(days=60),
        ),
        recorded_at=NOW,
    )
    if snapshot:
        place_hold(
            db,
            tenant_id=tenant,
            case_id=case.id,
            command=HoldTargetDefinition(
                cohort_fingerprint="0" * 64, cohort_snapshot=snapshot
            ),
            actor_id=ACTOR,
            recorded_at=NOW,
        )
    _age(database, db, tenant)
    entry = db.get(BinEntry, done.entry_id)

    # past the program's own question, as a removal from elsewhere would be
    with pytest.raises(DBAPIError, match="a legal hold is open"):
        recycle._remove(db, entry, ACTOR)
    db.rollback()


def _captured(monkeypatch) -> list:
    pages: list = []
    monkeypatch.setattr(web, "render", lambda _r, name, ctx: pages.append((name, ctx)))
    return pages


def test_the_screen_names_the_clash_and_draws(db, tenant, monkeypatch) -> None:
    done = _delete(db, tenant, _contact(db, tenant))
    _contact(db, tenant)
    pages = _captured(monkeypatch)
    web.bin_restore(
        None,
        done.entry_id,
        db=db,
        tenant=SimpleNamespace(id=tenant),
        party=SimpleNamespace(id=ACTOR),
    )
    name, context = pages[0]
    assert "already uses the same value" in context["error"]
    assert context["rows"][0]["type"] == "Contact"

    env = Environment(
        autoescape=True,
        loader=ChoiceLoader(
            [
                DictLoader({"shell": "{% block admin_content %}{% endblock %}"}),
                PrefixLoader({"records": FileSystemLoader(web.template_dir())}),
                PackageLoader("dotmac_ui", "templates"),
            ]
        ),
    )
    env.filters["local_datetime"] = str
    env.globals.update(
        surface=SimpleNamespace(shell="shell"),  # noqa: S604 - a template name
        surface_url=lambda route, **kw: f"/bin/{route}",
        csrf_token="t",
    )
    page = env.get_template(name).render(**context)
    assert "already uses the same value" in page
    assert "Restore" in page and "/bin/remove_form" in page
    env.get_template(name.replace("index", "remove")).render(
        entry_id=done.entry_id, label="Contact", count=1
    )
    settings = env.get_template(name.replace("index", "settings")).render(
        types=[recycle.type_setting(db, tenant_id=tenant, code=CODE)],
        removal_limit=recycle.removal_limit(db, tenant_id=tenant),
    )
    assert 'name="days"' in settings and 'value="30"' in settings
