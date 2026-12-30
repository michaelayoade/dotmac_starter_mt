"""Tickets in the recycle bin on PostgreSQL, with the real ticket, records and
files tables, signed in as ``app_user``.

A marker is typed into every free-text field, so "the text is gone" is checked
on the stored rows, read by a superuser.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_files import (
    FilePolicy,
    FileState,
    LocalDiskStorageProvider,
    attach_file,
    cleanup,
    get_file,
    install_storage,
    list_file_links,
    prepare_upload,
    purge_pending_deletions,
    stage_file,
)
from dotmac_files import (
    place_hold as place_file_hold,
)
from dotmac_files import (
    versions_dir as files_versions,
)
from dotmac_files.manifest import module as files_module
from dotmac_kernel import point_calls
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_numbering.service import SeriesConfiguration, allocate, configure_series
from dotmac_records import bin as recycle
from dotmac_records import versions_dir as records_versions
from dotmac_records.contracts import (
    FileSnapshot,
    HoldCaseDefinition,
    HoldTargetDefinition,
)
from dotmac_records.manifest import module as records_module
from dotmac_records.models import BinEntry
from dotmac_records.service import declare_record, open_hold_case, place_hold
from dotmac_ticketing import actions, conversation, relations, service
from dotmac_ticketing.bin import TICKET, TICKET_RECORD_TYPE
from dotmac_ticketing.contracts import (
    CreateTicket,
    FileRef,
    TicketActor,
    TicketFilter,
)
from dotmac_ticketing.manifest import module as ticketing_core
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketConfirmation,
    TicketLinkRow,
    TicketPerson,
    TicketRelation,
)
from dotmac_ticketing.ports import (
    NO_GUARD,
    TicketingPorts,
    clear_ticketing_ports,
    install_ticketing_ports,
    ticketing_ports,
)
from dotmac_ticketing.screens.files import StoredTicketFiles
from dotmac_ticketing.screens.manifest import module as ticketing_module
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.file_use_support import switch_purge_on
from tests.record_app_key import record_app_key
from tests.test_durable_timers_isolation import (
    KERNEL_VERSIONS,
    REPO_ROOT,
    _make_tenant,
    _superuser_url,
    _url_for,
)
from tests.test_records_bin_pg import (
    ASSEMBLY_VERSIONS,
    _hold_a_declared_record,
    _tenant_engine,
)
from tests.unit.test_records_lifecycle import _declaration, _seed_policy

# The database stamps bin dates itself, so the tests' clock is the real one.
NOW = datetime.now(UTC).replace(microsecond=0)
LATER = NOW + timedelta(days=31)
MARK = "ZZsecret"
TICKET_VERSIONS = REPO_ROOT / "packages/dotmac-ticketing/src/dotmac_ticketing"
NUMBERING_VERSIONS = (
    REPO_ROOT / "packages/dotmac-numbering/src/dotmac_numbering/migrations/versions"
)
PERSON, OTHER = uuid.uuid4(), uuid.uuid4()
STAFF = TicketActor.staff(PERSON)


def holds_all(_: str) -> bool:
    return True


class Application:
    """The application's side of the ports, as far as these commands go."""

    def assignable(self, db, scope, query):
        return []

    def can_be_assigned(self, db, scope, check) -> bool:
        return True

    can_team_be_assigned = can_be_assigned

    def teams(self, db, scope, query):
        return []

    team_members = teams

    def audit(self, db, scope, entry) -> None:
        pass

    def emit(self, db, scope, event) -> None:
        pass

    def names(self, db, scope, request):
        return {person: "Person" for person in request.ids}


@pytest.fixture(scope="module")
def database() -> Iterator[dict[str, str]]:
    superuser = _superuser_url()
    name = f"tktbin_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in ("app_user", "platform_api"):
            connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        from alembic.config import Config

        from alembic import command

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} "
            f"{TICKET_VERSIONS / 'migrations/versions'} {records_versions()} "
            f"{files_versions()} {NUMBERING_VERSIONS}",
        )
        config.attributes["module_plane_selections"] = tuple(
            ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
            for code in ("ticketing", "files", "numbering")
        )
        admin = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin
        command.upgrade(config, "heads")
        recorder = create_engine(_url_for(superuser, name))
        record_app_key(recorder)
        recorder.dispose()
        yield {
            "admin": admin,
            "app": _url_for(superuser, name, user="app_user"),
            "owner": _url_for(superuser, name),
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
def _bin_words_hold() -> Iterator[None]:
    """No handler did what the words of `records.record_type` don't say."""
    yield
    assert not [x for x in point_calls.listed() if x[0] == recycle.RECORD_TYPE_POINT]


@pytest.fixture
def tenant(database) -> uuid.UUID:
    return _make_tenant(database["admin"])


@pytest.fixture
def db(database, tenant) -> Iterator[Session]:
    engine = _tenant_engine(database["app"], tenant)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def storage(tmp_path, monkeypatch) -> LocalDiskStorageProvider:
    monkeypatch.setattr(cleanup, "_bound", None)
    provider = LocalDiskStorageProvider(tmp_path)
    install_storage(provider)
    return provider


@pytest.fixture(autouse=True)
def ports(kept_catalogues: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    modules = [records_module, ticketing_core, ticketing_module, files_module]
    install_audit_actions(AuditActionRegistry.from_manifests(modules))
    install_contributions(
        ContributionRegistry([records_module, ticketing_module, files_module])
    )
    application = Application()
    counter = iter(range(1, 10_000))
    install_ticketing_ports(
        TicketingPorts(
            people=application,
            recorder=application,
            guard=NO_GUARD,
            next_number=lambda db, scope, key: f"B-{next(counter)}",
            files=StoredTicketFiles(),
        )
    )
    yield
    clear_ticketing_ports()


def _upload(db, tenant, storage, content: bytes = b"a,b\n1,2\n") -> FileRef:
    prepared = prepare_upload(
        storage,
        scope=TenantScope(tenant),
        policy=FilePolicy(1000, frozenset({".csv"}), frozenset({"text/csv"})),
        original_filename="x.csv",
        declared_media_type="text/csv",
        chunks=[content],
        uploaded_by=PERSON,
    )
    return FileRef(stage_file(db, prepared=prepared).id)


def _open(db, tenant, **fields):
    return actions.open_ticket(
        db,
        scope=TenantScope(tenant),
        actor=STAFF,
        holds=holds_all,
        command=CreateTicket(**{"title": f"{MARK} title", **fields}),
        key=uuid.uuid4().hex,
    ).ticket


def _reply(db, tenant, ticket_id, body, *, internal=False, files=()):
    actions.reply(
        db,
        proof=None,
        scope=TenantScope(tenant),
        actor=STAFF,
        holds=holds_all,
        ticket_id=ticket_id,
        body=body,
        is_internal=internal,
        key=uuid.uuid4().hex,
        file_refs=files,
    )
    return db.scalar(
        select(TenantTicketComment.id).where(TenantTicketComment.body == body)
    )


def _full_ticket(db, tenant, storage):
    """A ticket with every kind of child, and two files."""
    scope = TenantScope(tenant)
    ticket = _open(
        db,
        tenant,
        description=f"{MARK} description",
        contact_name=f"{MARK} name",
        contact_email=f"{MARK}@example.test",
        contact_phone=f"{MARK}-phone",
        contact_address=f"{MARK} address",
        tags=(f"{MARK}-tag",),
    )
    other = _open(db, tenant, title="another")
    own = _upload(db, tenant, storage, b"a,b\n1,3\n")
    conversation.attach_files(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=ticket.id,
        expected_version=ticket.version,
        comment_id=None,
        refs=(own,),
        key=uuid.uuid4().hex,
    )
    attached = _upload(db, tenant, storage)
    kept = _reply(db, tenant, ticket.id, f"{MARK} reply", files=(attached,))
    removed = _reply(db, tenant, ticket.id, f"{MARK} removed", internal=True)
    current = service.get_ticket(db, scope=scope, ticket_id=ticket.id)
    conversation.delete_comment(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=ticket.id,
        expected_version=current.version,
        comment_id=removed,
    )
    db.add_all(
        [
            TicketPerson(
                tenant_id=tenant,
                ticket_id=ticket.id,
                person_id=OTHER,
                role="watcher",
                source="person",
                added_at=NOW,
            ),
            TicketLinkRow(
                tenant_id=tenant,
                ticket_id=ticket.id,
                kind="site",
                ref_text=f"{MARK} ref",
                label=f"{MARK} label",
            ),
            TicketRelation(
                tenant_id=tenant,
                ticket_id=other.id,
                other_id=ticket.id,
                kind="related",
                reason=f"{MARK} reason",
                actor_kind="staff",
                actor_id=PERSON,
                at=NOW,
            ),
            TicketConfirmation(
                tenant_id=tenant,
                ticket_id=ticket.id,
                round=1,
                state="asked",
                asked_at=NOW,
                note=f"{MARK} note",
            ),
        ]
    )
    db.flush()
    return ticket.id, other.id, kept, removed, own.file_id, attached.file_id


def _purge(db, tenant):
    """One pass of the files job's deleting step, after the request committed."""
    # Read now: the removal that marked the files took the clock's time, which
    # is later than NOW by however long the run has taken.
    after = datetime.now(UTC) + timedelta(seconds=1)
    switch_purge_on(db, tenant)
    return purge_pending_deletions(
        db, scope=TenantScope(tenant), requested_before=after, now=after
    )


def _delete(db, tenant, ticket_id, now=NOW):
    return recycle.delete_record(
        db,
        tenant_id=tenant,
        code=TICKET_RECORD_TYPE,
        record_id=ticket_id,
        actor_id=PERSON,
        now=now,
    )


def _visible(db, tenant, ticket_id) -> dict[str, int]:
    def count(model, *where) -> int:
        return db.scalar(select(func.count()).select_from(model).where(*where))

    rows = service.list_ticket_rows(
        db,
        scope=TenantScope(tenant),
        filters=TicketFilter(),
        sort="created_at",
        descending=False,
        limit=50,
    )
    return {
        "listed": sum(row.id == ticket_id for row in rows),
        "comments": count(
            TenantTicketComment, TenantTicketComment.ticket_id == ticket_id
        ),
        "people": count(TicketPerson, TicketPerson.ticket_id == ticket_id),
        "links": count(TicketLinkRow, TicketLinkRow.ticket_id == ticket_id),
        "related_from_the_other": count(
            TicketRelation, TicketRelation.other_id == ticket_id
        ),
        "confirmations": count(
            TicketConfirmation, TicketConfirmation.ticket_id == ticket_id
        ),
        "history": db.execute(
            text("SELECT count(*) FROM mod_tkt.ticket_changes WHERE ticket_id = :i"),
            {"i": ticket_id},
        ).scalar_one()
        > 0,
    }


def _stored(database, table: str, column: str, ticket_id) -> str:
    engine = create_engine(database["owner"])
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                f"SELECT row_to_json(t)::text FROM mod_tkt.{table} t "  # noqa: S608
                f"WHERE t.{column} = :i"
            ),
            {"i": ticket_id},
        ).scalars()
        found = " ".join(rows)
    engine.dispose()
    return found


def test_deleting_hides_the_ticket_and_restoring_returns_it(db, tenant, storage):
    scope = TenantScope(tenant)
    ticket, _other, _kept, removed, _own, _attached = _full_ticket(db, tenant, storage)
    before = _visible(db, tenant, ticket)
    assert before["comments"] == 2 and before["listed"] == 1
    done = _delete(db, tenant, ticket)
    assert set(_visible(db, tenant, ticket).values()) == {0}
    with pytest.raises(NotFoundError):
        service.get_ticket(db, scope=scope, ticket_id=ticket)
    with pytest.raises(NotFoundError):
        _reply(db, tenant, ticket, "late reply")
    with pytest.raises(DBAPIError, match="row-level security"):
        with db.begin_nested():
            db.add(
                TenantTicketComment(
                    tenant_id=tenant, ticket_id=ticket, body="late", is_internal=True
                )
            )
    recycle.restore_entry(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    assert _visible(db, tenant, ticket) == before
    # the comment a person had removed stays removed
    assert db.get(TenantTicketComment, removed).deleted_at is not None


def test_removal_deletes_the_ticket_and_releases_the_files(
    database, db, tenant, storage
) -> None:
    scope = TenantScope(tenant)
    ticket, _other, kept, _removed, own, attached = _full_ticket(db, tenant, storage)
    spare = _open(db, tenant, title="spare")
    untouched = _upload(db, tenant, storage, b"a,b\n9,9\n")
    conversation.attach_files(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=spare.id,
        expected_version=spare.version,
        comment_id=None,
        refs=(untouched,),
        key=uuid.uuid4().hex,
    )
    done = _delete(db, tenant, ticket)
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    for record_type, record_id in (
        ("ticketing.ticket", ticket),
        ("ticketing.ticket_comment", kept),
    ):
        assert not list_file_links(
            db, scope=scope, record_type=record_type, record_id=record_id
        )
    states = {
        name: get_file(db, scope=scope, file_id=found).state
        for name, found in (
            ("own", own),
            ("attached", attached),
            ("other", untouched.file_id),
        )
    }
    assert states == {
        "own": FileState.DELETION_PENDING,
        "attached": FileState.DELETION_PENDING,
        "other": FileState.AVAILABLE,
    }
    # nothing is deleted from storage before the commit; then it is, once
    key = get_file(db, scope=scope, file_id=attached).storage_key
    assert storage.exists(key)
    db.commit()
    assert _purge(db, tenant).purged == 2
    db.commit()
    assert not storage.exists(key)
    assert _purge(db, tenant).purged == 0
    for found in (own, attached):
        assert get_file(db, scope=scope, file_id=found).original_filename == ""

    for table, column in (
        ("tickets", "id"),
        ("ticket_comments", "ticket_id"),
        ("ticket_changes", "ticket_id"),
        ("ticket_confirmations", "ticket_id"),
        ("ticket_links", "ticket_id"),
        ("ticket_relations", "other_id"),
        ("ticket_people", "ticket_id"),
    ):
        assert _stored(database, table, column, ticket) == "", table


def _audit_rows(database, record_id) -> list[tuple[str, dict]]:
    engine = create_engine(database["owner"])
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT action, details FROM public.audit_events "
                "WHERE entity_id = :i ORDER BY action"
            ),
            {"i": str(record_id)},
        ).all()
    engine.dispose()
    return list(rows)


def test_removal_leaves_one_audit_line_with_only_the_number(
    database, db, tenant, storage
) -> None:
    ticket, *_ = _full_ticket(db, tenant, storage)
    number = service.get_ticket(db, scope=TenantScope(tenant), ticket_id=ticket).number
    done = _delete(db, tenant, ticket)
    _age(database, db, tenant)
    recycle.remove_due(db, tenant_id=tenant, now=LATER)
    db.commit()
    assert done.entry_id
    rows = _audit_rows(database, ticket)
    assert ("records.bin.remove", {"number": number}) in rows
    assert sum(action == "records.bin.remove" for action, _ in rows) == 1
    assert MARK not in repr(rows)


def _age(database, db, tenant) -> None:
    """Make every entry of the tenant due. Only the owner can."""
    db.commit()
    engine = create_engine(database["owner"])
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE mod_records.bin_entries SET remove_after = :at "
                "WHERE tenant_id = :t"
            ),
            {"at": NOW - timedelta(days=1), "t": tenant},
        )
    engine.dispose()


def _as_app(database, tenant, *statements: str, **values) -> None:
    """Plain SQL under the application's login, in one committed transaction."""
    engine = create_engine(database["app"])
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT set_config('app.current_tenant', :t, true), "
                    "set_config('app.show_deleted', 'on', true)"
                ),
                {"t": str(tenant)},
            )
            for statement in statements:
                connection.execute(text(statement), values)
    finally:
        engine.dispose()


def _refused(
    database, role, tenant, statement: str, because: str = "", **values
) -> None:
    engine = create_engine(database[role])
    try:
        with engine.connect() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(tenant)},
            )
            with pytest.raises(DBAPIError, match=because):
                connection.execute(text(statement), values)
    finally:
        engine.dispose()


_CALL = "SELECT public.remove_binned_record('mod_tkt', 'tickets', :t, :i, 'x')"


def test_nothing_of_a_ticket_outside_the_bin_can_be_deleted(
    database, db, tenant, storage
) -> None:
    ticket, *_ = _full_ticket(db, tenant, storage)
    db.commit()
    for role in ("app", "admin", "owner"):
        _refused(
            database,
            role,
            tenant,
            "DELETE FROM mod_tkt.ticket_changes WHERE ticket_id = :i",
            i=ticket,
        )
    _refused(
        database,
        "app",
        tenant,
        "DELETE FROM mod_tkt.ticket_confirmations WHERE ticket_id = :i",
        i=ticket,
    )
    _refused(database, "app", tenant, _CALL, "recycle bin", t=tenant, i=ticket)
    assert _stored(database, "ticket_changes", "ticket_id", ticket)
    # In the bin, still only through the function, and only for its own tenant.
    _delete(db, tenant, ticket)
    db.commit()
    _refused(
        database,
        "app",
        tenant,
        "DELETE FROM mod_tkt.ticket_changes WHERE ticket_id = :i",
        i=ticket,
    )
    _refused(
        database,
        "app",
        uuid.uuid4(),
        _CALL,
        "another organisation",
        t=tenant,
        i=ticket,
    )
    assert _stored(database, "tickets", "id", ticket)


@pytest.mark.parametrize("part", ["ticket", "comment"])
def test_the_database_itself_refuses_a_held_ticket(
    database, db, tenant, storage, part
) -> None:
    ticket, _other, kept, *_ = _full_ticket(db, tenant, storage)
    done = _delete(db, tenant, ticket)
    _hold_a_declared_record(
        db, tenant, f"ticketing:{ticket if part == 'ticket' else kept}"
    )
    db.commit()
    assert done.entry_id
    # marked "remove now", so only the hold stands in the way
    _as_app(
        database,
        tenant,
        "SELECT mod_records.mark_remove_now(:t, :e, :p)",
        t=tenant,
        e=done.entry_id,
        p=PERSON,
    )
    _refused(database, "app", tenant, _CALL, "hold", t=tenant, i=ticket)
    assert _stored(database, "ticket_changes", "ticket_id", ticket)


def test_a_ticket_marked_by_hand_is_not_removed(database, db, tenant, storage):
    ticket, *_ = _full_ticket(db, tenant, storage)
    db.commit()
    mark = (
        "UPDATE mod_tkt.tickets SET deleted_at = now(), "
        "bin_entry_id = gen_random_uuid() WHERE id = :i"
    )
    _as_app(database, tenant, mark, i=ticket)
    _refused(database, "app", tenant, _CALL, "no bin entry", t=tenant, i=ticket)
    assert _stored(database, "ticket_changes", "ticket_id", ticket)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO mod_records.bin_entries (id, tenant_id, record_type, "
        "record_id, item_count, deleted_by, deleted_at, remove_after) VALUES "
        "(gen_random_uuid(), :t, 'x', gen_random_uuid(), 1, :t, now(), now())",
        "UPDATE mod_records.bin_entries SET remove_after = now()",
        "UPDATE mod_records.bin_entries SET remove_now_by = :t",
        "UPDATE mod_records.bin_entries SET record_id = gen_random_uuid()",
    ],
)
def test_the_application_cannot_write_a_bin_entry(database, tenant, statement):
    _refused(database, "app", tenant, statement, "permission denied", t=tenant)


def test_the_database_keeps_the_date_and_writes_the_line(
    database, db, tenant, storage
) -> None:
    ticket, *_ = _full_ticket(db, tenant, storage)
    number = service.get_ticket(db, scope=TenantScope(tenant), ticket_id=ticket).number
    done = _delete(db, tenant, ticket)
    db.commit()
    _refused(database, "app", tenant, _CALL, "not due", t=tenant, i=ticket)
    _as_app(
        database,
        tenant,
        "SELECT mod_records.mark_remove_now(:t, :e, :p)",
        _CALL,
        t=tenant,
        e=done.entry_id,
        p=PERSON,
        i=ticket,
    )
    assert not _stored(database, "tickets", "id", ticket)
    rows = _audit_rows(database, ticket)
    assert ("records.bin.remove", {"number": number}) in rows


def test_an_entry_of_no_days_names_who_deleted(database, db, tenant) -> None:
    entry, record = uuid.uuid4(), uuid.uuid4()
    _as_app(
        database,
        tenant,
        "SELECT mod_records.open_bin_entry(:t, :e, 'x', :i, 1, :p, 0, now())",
        t=tenant,
        e=entry,
        i=record,
        p=PERSON,
    )
    assert db.get(BinEntry, entry).remove_now_by == PERSON


@pytest.mark.parametrize("table", ["legal_hold_cases", "legal_hold_targets"])
def test_the_application_cannot_delete_a_hold(database, tenant, table) -> None:
    _refused(
        database,
        "app",
        tenant,
        f"DELETE FROM mod_records.{table}",  # noqa: S608
        "permission denied",
    )


def test_no_audit_line_of_a_ticket_holds_its_text(database, db, tenant, storage):
    ticket, *_ = _full_ticket(db, tenant, storage)
    done = _delete(db, tenant, ticket)
    recycle.restore_entry(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    done = _delete(db, tenant, ticket)
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    db.commit()
    engine = create_engine(database["owner"])
    with engine.connect() as connection:
        lines = connection.execute(
            text(
                "SELECT row_to_json(a)::text FROM public.audit_events a "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        ).scalars()
        written = "\n".join(lines)
    engine.dispose()
    assert "records.bin.remove" in written
    # subject, comment and file text of the full ticket all carry the mark
    assert MARK not in written


def test_a_removed_tickets_number_is_not_given_out_again(db, tenant) -> None:
    scope = TenantScope(tenant)
    configure_series(
        db,
        scope=scope,
        configuration=SeriesConfiguration(series_code="tickets", prefix="TKT"),
    )
    current = ticketing_ports()
    install_ticketing_ports(
        replace(
            current,
            next_number=lambda db, scope, key: (
                allocate(
                    db,
                    scope=scope,
                    series_code="tickets",
                    reference_date=NOW.date(),
                    idempotency_key=key,
                ).formatted_number
            ),
        )
    )
    first = _open(db, tenant, title="first")
    taken, ticket_id = first.number, first.id
    done = _delete(db, tenant, ticket_id)
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    second = _open(db, tenant, title="second").number
    assert (taken, second) == ("TKT-000001", "TKT-000002")


@pytest.mark.parametrize("part", ["comment", "file"])
def test_a_hold_on_a_part_of_a_ticket_keeps_it(db, tenant, storage, part):
    ticket, _other, kept, _removed, _own, attached = _full_ticket(db, tenant, storage)
    target = kept if part == "comment" else attached
    _hold_a_declared_record(db, tenant, f"ticketing:{target}")
    done = _delete(db, tenant, ticket)
    assert recycle.remove_due(db, tenant_id=tenant, now=LATER).held == 1
    with pytest.raises(recycle.BinHeld):
        recycle.remove_now(
            db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON
        )


@pytest.mark.parametrize("case", ["held", "in_retention", "final"])
def test_a_declared_record_of_an_attached_file_keeps_the_ticket(
    database, db, tenant, storage, case
) -> None:
    """The record names the file in `file_id`, not in its source id. Removing
    the ticket would delete the bytes, which cannot be undone."""
    ticket, _other, _kept, _removed, _own, attached = _full_ticket(db, tenant, storage)
    series, schedule, actor = _seed_policy(db, tenant)
    command = _declaration(series, schedule, actor)
    evidence = FileSnapshot(attached, "sha256:" + "a" * 64, "text/csv", 8)
    record = declare_record(
        db, tenant_id=tenant, command=replace(command, file=evidence)
    )
    if case == "held":
        _hold(db, tenant, record.id, actor)
    if case == "final":
        record.state = "destroyed"
        db.flush()
    done = _delete(db, tenant, ticket)
    if case == "final":
        _age(database, db, tenant)
    run = recycle.remove_due(db, tenant_id=tenant, now=LATER)
    if case == "final":
        assert (run.removed, run.held) == (1, 0)
        # The record still stores the file's id, so the bytes stay.
        found = get_file(db, scope=TenantScope(tenant), file_id=attached)
        assert found.state == FileState.AVAILABLE
        return
    assert (run.removed, run.held) == (0, 1)
    with pytest.raises(recycle.BinHeld):
        recycle.remove_now(
            db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON
        )
    state = get_file(db, scope=TenantScope(tenant), file_id=attached).state
    assert state == FileState.AVAILABLE


def _hold(db, tenant, record_id, actor) -> None:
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
        command=HoldTargetDefinition(record_id=record_id),
        actor_id=actor,
        recorded_at=NOW,
    )


def test_a_ticket_others_were_merged_into_is_not_deleted(db, tenant) -> None:
    source, target = _open(db, tenant), _open(db, tenant)
    relations.merge(
        db,
        scope=TenantScope(tenant),
        actor=STAFF,
        holds=holds_all,
        ticket_id=source.id,
        expected_version=source.version,
        into_id=target.id,
        into_version=target.version,
        reason=None,
    )
    with pytest.raises(recycle.BinRefused, match="merged"):
        _delete(db, tenant, target.id)
    _delete(db, tenant, source.id)


def test_a_merge_target_stays_while_its_source_is_in_the_bin(db, tenant) -> None:
    source, target = _open(db, tenant).id, _open(db, tenant).id
    relations.merge(
        db,
        scope=TenantScope(tenant),
        actor=STAFF,
        holds=holds_all,
        ports=ticketing_ports(),
        ticket_id=source,
        expected_version=db.get(TenantTicket, source).version,
        into_id=target,
        into_version=db.get(TenantTicket, target).version,
        reason="same fault",
    )
    first = _delete(db, tenant, source)
    second = _delete(db, tenant, target)
    with pytest.raises(recycle.BinHeld, match="merged into this one"):
        recycle.remove_now(
            db, tenant_id=tenant, entry_id=second.entry_id, actor_id=PERSON
        )
    recycle.remove_now(db, tenant_id=tenant, entry_id=first.entry_id, actor_id=PERSON)
    recycle.remove_now(db, tenant_id=tenant, entry_id=second.entry_id, actor_id=PERSON)


def test_another_organisation_cannot_delete_or_restore(database, db, tenant) -> None:
    ticket = _open(db, tenant).id
    db.commit()
    other = _make_tenant(database["admin"])
    engine = _tenant_engine(database["app"], other)
    with Session(engine) as stranger:
        with pytest.raises(recycle.BinNotFound):
            _delete(stranger, other, ticket)
    engine.dispose()


def test_the_handler_finds_and_exports_without_secrets(db, tenant, storage) -> None:
    from dotmac_kernel.recycle_bin import PersonQuery

    ticket, *_ = _full_ticket(db, tenant, storage)
    scope = TenantScope(tenant)
    query = PersonQuery(email=f"{MARK}@EXAMPLE.test")
    assert [hit.record_id for hit in TICKET.find(db, scope, query)] == [ticket]
    rows = TICKET.export(db, scope, ticket)
    assert len(rows["comments"]) == 2 and rows["ticket"][0]["title"]
    assert all("token_digest" not in row for row in rows["confirmations"])
    assert ticketing_core.code == "ticketing"


def test_the_purge_is_a_declared_daily_job(db, tenant, storage) -> None:
    from types import SimpleNamespace

    from dotmac_durable_timers.jobs import JobCatalogue
    from dotmac_durable_timers.manifest import module as timers_module
    from dotmac_files import request_deletion
    from dotmac_kernel.modules import ModuleRegistry

    # The job also asks the declared file uses, which the files module takes.
    install_contributions(
        ContributionRegistry([records_module, ticketing_module, files_module])
    )
    catalogue = JobCatalogue.from_registry(
        ModuleRegistry([files_module, timers_module]),
        module_planes=(ModulePlaneSelection("files", (ModulePlane.TENANT,)),),
    )
    entry = catalogue.get("files", "file_cleanup")
    assert entry is not None and not entry.spec.pausable
    scope = TenantScope(tenant)
    found = _upload(db, tenant, storage).file_id
    request_deletion(db, scope=scope, file_id=found, now=NOW)
    switch_purge_on(db, tenant)
    db.commit()
    outcome = catalogue.handler(entry)(
        db, scope, SimpleNamespace(started_at=NOW + timedelta(seconds=1))
    )
    assert outcome.counters == {
        "marked": 0,
        "purged": 1,
        "failed": 0,
        "originals_retained": 0,
    }
    assert get_file(db, scope=scope, file_id=found).state == FileState.PURGED


# -- D-1896: a file another record uses, or a hold keeps ----------------------


@pytest.mark.parametrize("road", ["press", "job"])
def test_a_ticket_goes_though_a_sent_message_holds_its_file(
    database, db, tenant, storage, road
) -> None:
    scope = TenantScope(tenant)
    ticket, _other, _kept, _removed, own, attached = _full_ticket(db, tenant, storage)
    message = uuid.uuid4()
    # what an answer carried into its conversation does
    attach_file(
        db,
        scope=scope,
        file_id=attached,
        record_type="inbox.message",
        record_id=message,
        now=NOW,
        shared=True,
    )
    done = _delete(db, tenant, ticket)
    if road == "press":
        recycle.remove_now(
            db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON
        )
    else:
        _age(database, db, tenant)
        assert recycle.remove_due(db, tenant_id=tenant, now=LATER).removed == 1
    assert get_file(db, scope=scope, file_id=attached).state == FileState.AVAILABLE
    assert get_file(db, scope=scope, file_id=own).state == FileState.DELETION_PENDING
    links = list_file_links(
        db, scope=scope, record_type="inbox.message", record_id=message
    )
    assert [link.file_id for link in links] == [attached]
    db.commit()
    assert _stored(database, "tickets", "id", ticket) == ""


def test_a_held_file_stays_when_its_ticket_goes(database, db, tenant, storage) -> None:
    scope = TenantScope(tenant)
    ticket, _other, _kept, _removed, own, attached = _full_ticket(db, tenant, storage)
    place_file_hold(
        db,
        scope=scope,
        file_id=attached,
        reason="kept for a case",
        placed_by=PERSON,
        now=NOW,
    )
    done = _delete(db, tenant, ticket)
    recycle.remove_now(db, tenant_id=tenant, entry_id=done.entry_id, actor_id=PERSON)
    assert get_file(db, scope=scope, file_id=attached).state == FileState.AVAILABLE
    assert get_file(db, scope=scope, file_id=own).state == FileState.DELETION_PENDING
    db.commit()
    assert _stored(database, "tickets", "id", ticket) == ""
