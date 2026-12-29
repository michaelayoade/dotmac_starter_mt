"""Brand versions: append-only history, "as of" reads, stale saves, the lock fix.

In-memory SQLite: logic only. The database rules (one active profile per scope,
append-only grants, forced row rules, the bp_0003 copy) are proven on real
PostgreSQL in `tests/test_brand_profiles_versions_pg.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_brand_profiles import (
    BrandFiles,
    BrandProfile,
    BrandProfileVersion,
    LockedFieldError,
    ProfileFields,
    ProfileRefusedError,
    StaleVersionError,
    UpsertTenantProfileCommand,
    activate_tenant_profile,
    get_version,
    legal_values,
    list_versions,
    module,
    resolve_for_tenant,
    restore_tenant_profile_version,
    retire_tenant_profile,
    upsert_tenant_profile,
)
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Base
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

_TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
_OTHER = uuid.UUID("22222222-2222-2222-2222-222222222222")
_RESELLER = uuid.UUID("33333333-3333-3333-3333-333333333333")
_TENANT_SCOPE = ("tenant", None)


@pytest.fixture(autouse=True)
def _audit() -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


@pytest.fixture
def db() -> Generator[Session, None, None]:
    engine = create_engine("sqlite://", future=True)

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS mod_brand")

    @event.listens_for(engine, "begin")
    def _begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[
            t
            for t in Base.metadata.tables.values()
            if t.schema == "mod_brand"
            or t.name
            in {
                "idempotency_records",
                "platform_idempotency_records",
                "audit_events",
                "platform_audit_events",
                "platform_admins",
                "tenants",
                "parties",
            }
        ],
    )
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _key() -> str:
    return f"cmd-{uuid.uuid4().hex[:12]}"


def save(
    db,
    *,
    code="tenant-brand",
    scope=_TENANT_SCOPE,
    tenant=_TENANT,
    above=(),
    expected=None,
    lock=(),
    by="alice",
    reason=None,
    **fields,
):
    return upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=_key(),
            tenant_id=tenant,
            scope_type=scope[0],
            scope_id=scope[1],
            profile_code=code,
            fields=ProfileFields(**{"display_name": "Acme", **fields}),
            saved_by=by,
            expected_version=expected,
            lock=lock,
            reason=reason,
            above=above,
        ),
    )


def activate(db, profile_id, version, *, tenant=_TENANT):
    activate_tenant_profile(
        db,
        command_id=_key(),
        tenant_id=tenant,
        profile_id=profile_id,
        saved_by="alice",
        expected_version=version,
    )


# ── history ─────────────────────────────────────────────────────────────────


def test_every_save_adds_one_complete_version_with_person_and_reason(db) -> None:
    pid = save(db, reason="first", support_phone="1")
    save(db, expected=1, by="bob", display_name="Acme 2")
    versions = list_versions(db, tenant_id=_TENANT, profile_id=pid)
    assert [v.version for v in versions] == [2, 1]
    one, two = versions[1], versions[0]
    assert (one.saved_by, one.reason) == ("alice", "first")
    assert two.saved_by == "bob"
    # complete rows: version 2 carries the phone it did not touch
    assert (two.display_name, two.support_phone) == ("Acme 2", "1")
    assert one.display_name == "Acme"
    assert two.started_at >= one.started_at


def test_the_head_holds_no_brand_values() -> None:
    names = set(BrandProfile.__table__.columns.keys())
    assert not names & {"display_name", "legal_name", "primary_hex", "locked_fields"}
    assert {"record_version", "status", "scope_type", "scope_id"} <= names


def test_a_save_needs_the_person_who_made_it(db) -> None:
    for bad in ("", "  "):
        with pytest.raises(ProfileRefusedError, match="person"):
            save(db, by=bad)


def test_a_new_profile_cannot_claim_an_opened_version(db) -> None:
    with pytest.raises(StaleVersionError):
        save(db, expected=3)


def test_the_clock_decides_the_start_time_so_there_is_no_backdating(db) -> None:
    pid = save(db)
    before = datetime.now(UTC)
    save(db, expected=1, display_name="Two")
    version = get_version(db, tenant_id=_TENANT, profile_id=pid, version=2)
    assert version is not None
    started = version.started_at
    started = started if started.tzinfo else started.replace(tzinfo=UTC)
    assert started >= before - timedelta(seconds=1)
    assert "started_at" not in UpsertTenantProfileCommand.__dataclass_fields__


# ── stale saves ─────────────────────────────────────────────────────────────


def test_a_save_from_an_old_version_is_refused_and_changes_nothing(db) -> None:
    pid = save(db)
    save(db, expected=1, display_name="Tab one")
    with pytest.raises(StaleVersionError) as raised:
        save(db, expected=1, display_name="Tab two")
    assert (raised.value.expected, raised.value.current) == (1, 2)
    assert len(list_versions(db, tenant_id=_TENANT, profile_id=pid)) == 2


def test_changing_an_existing_profile_needs_the_opened_version(db) -> None:
    save(db)
    with pytest.raises(StaleVersionError):
        save(db, display_name="No version given")


def test_a_profile_cannot_move_to_another_scope(db) -> None:
    save(db)
    with pytest.raises(ProfileRefusedError, match="another scope"):
        save(db, expected=1, scope=("reseller", _RESELLER))


def test_the_old_display_fields_are_not_accepted_any_more(db) -> None:
    with pytest.raises(ProfileRefusedError, match="display settings"):
        save(db, default_timezone="Africa/Lagos")
    with pytest.raises(ProfileRefusedError, match="display settings"):
        save(db, default_locale="en")


# ── "as of" ─────────────────────────────────────────────────────────────────


def _activate_and_edit(db):
    pid = save(db, support_phone="old")
    activate(db, pid, 1)
    save(db, expected=2, support_phone="new")
    return pid


def test_current_read_sees_the_newest_version(db) -> None:
    _activate_and_edit(db)
    brand = resolve_for_tenant(db, tenant_id=_TENANT, chain=[_TENANT_SCOPE])
    assert brand.get("support_phone") == "new"


def test_as_of_reads_the_version_that_was_in_force(db) -> None:
    pid = _activate_and_edit(db)
    # Pin the three start times so the test does not depend on the clock.
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    for number, offset in ((1, 0), (2, 10), (3, 20)):
        row = get_version(db, tenant_id=_TENANT, profile_id=pid, version=number)
        row.started_at = t0 + timedelta(days=offset)
    db.flush()

    def phone(moment):
        brand = resolve_for_tenant(
            db, tenant_id=_TENANT, chain=[_TENANT_SCOPE], as_of=moment
        )
        return brand.get("support_phone")

    assert phone(t0 + timedelta(days=5)) is None  # v1 was still a draft
    assert phone(t0 + timedelta(days=10)) == "old"
    assert phone(t0 + timedelta(days=15)) == "old"
    assert phone(t0 + timedelta(days=20)) == "new"
    assert phone(t0 - timedelta(days=1)) is None  # before any version
    assert phone(t0 + timedelta(days=3650)) == "new"  # the future is "now"
    naive = (t0 + timedelta(days=15)).replace(tzinfo=None)
    assert phone(naive) == "old"  # treated as UTC


def test_a_retired_profile_still_answers_for_the_time_it_was_active(db) -> None:
    pid = save(db, support_phone="old")
    activate(db, pid, 1)
    retire_tenant_profile(
        db,
        command_id=_key(),
        tenant_id=_TENANT,
        profile_id=pid,
        saved_by="alice",
        expected_version=2,
    )
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    for number, offset in ((1, 0), (2, 1), (3, 30)):
        get_version(
            db, tenant_id=_TENANT, profile_id=pid, version=number
        ).started_at = t0 + timedelta(days=offset)
    db.flush()
    now = resolve_for_tenant(db, tenant_id=_TENANT, chain=[_TENANT_SCOPE])
    then = resolve_for_tenant(
        db, tenant_id=_TENANT, chain=[_TENANT_SCOPE], as_of=t0 + timedelta(days=10)
    )
    assert now.values == {}
    assert then.get("support_phone") == "old"


def test_restore_makes_a_new_version_from_an_old_one(db) -> None:
    pid = save(db, support_phone="first")
    save(db, expected=1, support_phone="second")
    restore_tenant_profile_version(
        db,
        command_id=_key(),
        tenant_id=_TENANT,
        profile_id=pid,
        version=1,
        expected_version=2,
        saved_by="carol",
    )
    versions = list_versions(db, tenant_id=_TENANT, profile_id=pid)
    assert [v.version for v in versions] == [3, 2, 1]
    assert versions[0].support_phone == "first"
    assert versions[0].reason == "restored from version 1"
    assert versions[1].support_phone == "second"  # history kept


def test_restore_of_an_unknown_version_or_from_a_stale_tab_is_refused(db) -> None:
    pid = save(db)
    with pytest.raises(ProfileRefusedError, match="not found"):
        restore_tenant_profile_version(
            db,
            command_id=_key(),
            tenant_id=_TENANT,
            profile_id=pid,
            version=9,
            expected_version=1,
            saved_by="x",
        )
    with pytest.raises(StaleVersionError):
        restore_tenant_profile_version(
            db,
            command_id=_key(),
            tenant_id=_TENANT,
            profile_id=pid,
            version=1,
            expected_version=5,
            saved_by="x",
        )


# ── one active profile per scope ────────────────────────────────────────────


def test_a_second_active_profile_for_a_scope_is_refused(db) -> None:
    a = save(db, code="a")
    b = save(db, code="b")
    activate(db, a, 1)
    with pytest.raises(ProfileRefusedError, match="already has an active"):
        activate(db, b, 1)


def test_the_database_index_backs_the_rule_for_both_kinds_of_scope(db) -> None:
    for scope in (_TENANT_SCOPE, ("reseller", _RESELLER)):
        first = BrandProfile(
            tenant_id=_TENANT,
            scope_type=scope[0],
            scope_id=scope[1],
            profile_code=f"x-{scope[0]}",
            status="active",
            record_version=1,
        )
        second = BrandProfile(
            tenant_id=_TENANT,
            scope_type=scope[0],
            scope_id=scope[1],
            profile_code=f"y-{scope[0]}",
            status="active",
            record_version=1,
        )
        db.add(first)
        db.flush()
        db.add(second)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_drafts_and_retired_profiles_do_not_count(db) -> None:
    a = save(db, code="a")
    save(db, code="b")
    save(db, code="c")
    activate(db, a, 1)
    retire_tenant_profile(
        db,
        command_id=_key(),
        tenant_id=_TENANT,
        profile_id=a,
        saved_by="alice",
        expected_version=2,
    )
    b = db.execute(
        select(BrandProfile.id).where(BrandProfile.profile_code == "b")
    ).scalar_one()
    activate(db, b, 1)  # allowed: a is retired


# ── the lock fix ────────────────────────────────────────────────────────────


def _tenant_locks(db, *fields, **values):
    pid = save(db, code="tenant", lock=fields, **values)
    activate(db, pid, 1)
    return pid


def test_a_reseller_cannot_save_a_field_the_tenant_locked(db) -> None:
    _tenant_locks(db, "support_phone", support_phone="tenant")
    with pytest.raises(LockedFieldError) as raised:
        save(
            db,
            code="reseller",
            scope=("reseller", _RESELLER),
            above=[_TENANT_SCOPE],
            support_phone="reseller",
        )
    assert (raised.value.field, raised.value.level) == ("support_phone", "tenant")


def test_a_reseller_may_save_fields_nobody_locked(db) -> None:
    _tenant_locks(db, "support_phone", support_phone="tenant")
    save(
        db,
        code="reseller",
        scope=("reseller", _RESELLER),
        above=[_TENANT_SCOPE],
        support_email="r@example.com",
    )


def test_the_broadest_holder_is_named_when_several_levels_lock(db) -> None:
    _tenant_locks(db, "support_phone", support_phone="tenant")
    mid = save(
        db,
        code="mid",
        scope=("reseller", _RESELLER),
        lock=["support_phone"],
        support_phone="mid",
    )
    activate(db, mid, 1)
    org = uuid.uuid4()
    with pytest.raises(LockedFieldError) as raised:
        save(
            db,
            code="org",
            scope=("organisation", org),
            above=[_TENANT_SCOPE, ("reseller", _RESELLER)],
            support_phone="org",
        )
    assert raised.value.level == "tenant"


def test_a_draft_lock_does_not_bind_anyone_until_it_is_active(db) -> None:
    save(db, code="tenant", lock=["support_phone"], support_phone="tenant")
    save(
        db,
        code="reseller",
        scope=("reseller", _RESELLER),
        above=[_TENANT_SCOPE],
        support_phone="reseller",
    )


def test_a_locked_legal_name_locks_the_whole_legal_pair(db) -> None:
    _tenant_locks(
        db,
        "legal_name",
        legal_name="Tenant Ltd",
        legal_address={"line1": "1 Road"},
    )
    with pytest.raises(LockedFieldError):
        save(
            db,
            code="reseller",
            scope=("reseller", _RESELLER),
            above=[_TENANT_SCOPE],
            legal_address={"line1": "2 Street"},
        )


def test_restore_is_refused_for_a_field_locked_since(db) -> None:
    pid = save(
        db,
        code="reseller",
        scope=("reseller", _RESELLER),
        support_phone="r1",
    )
    save(
        db,
        code="reseller",
        scope=("reseller", _RESELLER),
        expected=1,
        support_phone="r2",
    )
    _tenant_locks(db, "support_phone", support_phone="tenant")
    with pytest.raises(LockedFieldError):
        restore_tenant_profile_version(
            db,
            command_id=_key(),
            tenant_id=_TENANT,
            profile_id=pid,
            version=1,
            expected_version=2,
            saved_by="x",
            above=[_TENANT_SCOPE],
        )


# ── legal identity by level ─────────────────────────────────────────────────


def test_legal_values_come_whole_from_the_asked_level_and_are_never_inherited(
    db,
) -> None:
    pid = save(
        db,
        legal_name="Tenant Ltd",
        legal_address={"line1": "1 Road", "city": "Lagos"},
    )
    activate(db, pid, 1)
    got = legal_values(db, tenant_id=_TENANT, scope_type="tenant")
    assert got is not None
    assert (got.legal_name, got.level, got.version) == ("Tenant Ltd", "tenant", 2)
    assert got.legal_address["city"] == "Lagos"
    # the reseller level has nothing of its own: no fallback to the tenant's
    assert (
        legal_values(db, tenant_id=_TENANT, scope_type="reseller", scope_id=_RESELLER)
        is None
    )


def test_half_a_legal_identity_is_not_an_identity(db) -> None:
    only_name = save(db, legal_name="Name only")
    activate(db, only_name, 1)
    assert legal_values(db, tenant_id=_TENANT, scope_type="tenant") is None


def test_legal_values_as_of_answer_for_the_time_asked(db) -> None:
    pid = save(db, legal_name="Old Ltd", legal_address={"line1": "1"})
    activate(db, pid, 1)
    save(db, expected=2, legal_name="New Ltd")
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    for number, offset in ((1, 0), (2, 1), (3, 30)):
        get_version(
            db, tenant_id=_TENANT, profile_id=pid, version=number
        ).started_at = t0 + timedelta(days=offset)
    db.flush()
    old = legal_values(
        db, tenant_id=_TENANT, scope_type="tenant", as_of=t0 + timedelta(days=5)
    )
    new = legal_values(db, tenant_id=_TENANT, scope_type="tenant")
    assert old is not None and old.legal_name == "Old Ltd"
    assert new is not None and new.legal_name == "New Ltd"


# ── tenants stay apart ──────────────────────────────────────────────────────


def test_one_tenants_versions_are_not_another_tenants(db) -> None:
    pid = save(db)
    other = save(db, tenant=_OTHER)
    assert get_version(db, tenant_id=_OTHER, profile_id=pid, version=1) is None
    assert get_version(db, tenant_id=_TENANT, profile_id=other, version=1) is None
    assert resolve_for_tenant(db, tenant_id=_OTHER, chain=[_TENANT_SCOPE]).values == {}


# ── the files interface ─────────────────────────────────────────────────────


def test_brand_files_is_a_shape_a_store_can_fit() -> None:
    class Fits:
        def save(self, db, *, scope, filename, media_type, chunks, max_bytes=None):
            return uuid.uuid4()

        def read_target(self, db, *, scope, file_ref):
            return file_ref

        def read_checked(self, *, scope, target):
            return b""

    class Missing:
        def save(self, db, *, scope, filename, media_type, chunks, max_bytes=None):
            return uuid.uuid4()

    assert isinstance(Fits(), BrandFiles)
    assert not isinstance(Missing(), BrandFiles)


def test_a_version_row_is_never_updated_by_the_service(db) -> None:
    pid = save(db, support_phone="a")
    first = get_version(db, tenant_id=_TENANT, profile_id=pid, version=1)
    snapshot = {
        c: getattr(first, c) for c in ("display_name", "support_phone", "saved_by")
    }
    for n in range(2, 5):
        save(db, expected=n - 1, support_phone=f"p{n}")
    db.expire_all()
    again = get_version(db, tenant_id=_TENANT, profile_id=pid, version=1)
    assert {c: getattr(again, c) for c in snapshot} == snapshot
    assert isinstance(again, BrandProfileVersion)
