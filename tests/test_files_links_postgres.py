"""PostgreSQL proofs for file links: isolation, grants and two-connection races.

The reference assembly installs neither ``files`` nor ``expenses``, so both
lineages are composed in a scratch database. SQLite can prove none of this.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from dotmac_expenses import (
    AttachStoredReceipt,
    ClaimLineDraft,
    CreateCategory,
    CreateClaim,
    ReviseClaim,
    attach_stored_receipt,
    create_category,
    create_claim,
    revise_claim,
)
from dotmac_expenses.manifest import module as expenses
from dotmac_files import (
    FileAlreadyLinked,
    FileInUse,
    InvalidFileState,
    UploaderUnknown,
    attach_file,
    get_file,
    list_file_links,
    request_deletion,
    require_uploader,
)
from dotmac_files.manifest import module as files
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.models import Party, PartyPerson, PartyType
from dotmac_kernel.namespaces import NamespaceRegistry
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
VERSIONS = [
    ROOT / "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
    ROOT / "alembic/versions",
    ROOT / "packages/dotmac-files/src/dotmac_files/migrations/versions",
    ROOT / "packages/dotmac-expenses/src/dotmac_expenses/migrations/versions",
]
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
BOTH = (ModulePlane.TENANT, ModulePlane.PLATFORM)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — file links need PostgreSQL")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{dbname}"


def _config(planes: tuple[ModulePlane, ...]):
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("version_locations", " ".join(map(str, VERSIONS)))
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(module="files", planes=planes),
    )
    return cfg


@pytest.fixture
def scratch() -> Iterator[Callable[[tuple[ModulePlane, ...]], tuple[str, str]]]:
    superuser = _superuser_url()
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    names: list[str] = []

    def make(planes: tuple[ModulePlane, ...]) -> tuple[str, str]:
        from alembic import command

        name = f"file_links_{uuid.uuid4().hex[:12]}"
        with server.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        names.append(name)
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as conn:
            conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(_config(planes), "heads")
        return admin_url, _url_for(superuser, name, user="app_user")

    try:
        yield make
    finally:
        for name in names:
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


def _tenant(admin_url: str) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:id, :s, :s)"),
            {"id": tenant_id, "s": f"t{tenant_id.hex[:10]}"},
        )
    engine.dispose()
    return tenant_id


def _session(app_url: str, tenant_id: uuid.UUID) -> Session:
    session = Session(create_engine(app_url))
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, false)"),
        {"t": str(tenant_id)},
    )
    return session


def _file(
    app_url: str, tenant_id: uuid.UUID, uploader: uuid.UUID | None = None
) -> uuid.UUID:
    file_id = uuid.uuid4()
    with _session(app_url, tenant_id) as db:
        db.execute(
            text(
                "INSERT INTO mod_files.stored_files (id, tenant_id, provider_code, "
                "storage_key, original_filename, size_bytes, declared_media_type, "
                "detected_media_type, checksum_sha256, state, uploaded_by) "
                "VALUES (:id, :t, "
                "'memory', :key, 'proof.pdf', 9, 'application/pdf', "
                "'application/pdf', :digest, 'available', :uploader)"
            ),
            {
                "id": file_id,
                "t": tenant_id,
                "key": f"tenants/{tenant_id}/files/{file_id}",
                "digest": f"sha256:{'0' * 64}",
                "uploader": uploader,
            },
        )
        db.commit()
    return file_id


def _attach(db: Session, tenant_id: uuid.UUID, file_id: uuid.UUID, record: uuid.UUID):
    return attach_file(
        db,
        scope=TenantScope(tenant_id),
        file_id=file_id,
        record_type="expenses.receipt",
        record_id=record,
        now=NOW,
    )


def _delete(db: Session, tenant_id: uuid.UUID, file_id: uuid.UUID):
    return request_deletion(db, scope=TenantScope(tenant_id), file_id=file_id, now=NOW)


def _race(app_url: str, tenant_id: uuid.UUID, first, second) -> type | None:
    """Run ``second`` while ``first`` is uncommitted; return what it raised."""
    holder = _session(app_url, tenant_id)
    waiter = _session(app_url, tenant_id)
    outcome: list[type | None] = []

    def run() -> None:
        try:
            second(waiter)
            waiter.commit()
            outcome.append(None)
        except Exception as exc:
            waiter.rollback()
            outcome.append(type(exc))

    try:
        first(holder)
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the second connection did not wait for the lock"
        holder.commit()
        thread.join(15)
        assert not thread.is_alive()
    finally:
        holder.close()
        waiter.close()
    return outcome[0]


def test_attach_first_then_deletion_is_refused(scratch) -> None:
    admin_url, app_url = scratch(BOTH)
    tenant = _tenant(admin_url)
    file_id = _file(app_url, tenant)
    assert (
        _race(
            app_url,
            tenant,
            lambda db: _attach(db, tenant, file_id, uuid.uuid4()),
            lambda db: _delete(db, tenant, file_id),
        )
        is FileInUse
    )


def test_deletion_first_then_attach_is_refused(scratch) -> None:
    admin_url, app_url = scratch(BOTH)
    tenant = _tenant(admin_url)
    file_id = _file(app_url, tenant)

    def attach_after_an_earlier_read(db: Session) -> None:
        # The row is already in this session, still "available".
        stale = get_file(db, scope=TenantScope(tenant), file_id=file_id)
        assert stale.state == "available"
        _attach(db, tenant, file_id, uuid.uuid4())

    assert (
        _race(
            app_url,
            tenant,
            lambda db: _delete(db, tenant, file_id),
            attach_after_an_earlier_read,
        )
        is InvalidFileState
    )


def test_two_records_claiming_one_file_get_one_winner(scratch) -> None:
    admin_url, app_url = scratch(BOTH)
    tenant = _tenant(admin_url)
    file_id = _file(app_url, tenant)
    winner = uuid.uuid4()
    assert (
        _race(
            app_url,
            tenant,
            lambda db: _attach(db, tenant, file_id, winner),
            lambda db: _attach(db, tenant, file_id, uuid.uuid4()),
        )
        is FileAlreadyLinked
    )
    with _session(app_url, tenant) as db:
        rows = db.execute(text("SELECT record_id FROM mod_files.file_links"))
        assert rows.scalars().all() == [winner]


def test_links_are_isolated_and_cannot_be_rewritten_or_removed(scratch) -> None:
    admin_url, app_url = scratch(BOTH)
    tenant_a, tenant_b = _tenant(admin_url), _tenant(admin_url)
    file_id, record = _file(app_url, tenant_a), uuid.uuid4()
    with _session(app_url, tenant_a) as db:
        _attach(db, tenant_a, file_id, record)
        db.commit()
    with _session(app_url, tenant_b) as db:
        count = db.scalar(text("SELECT count(*) FROM mod_files.file_links"))
        assert count == 0
        assert not list_file_links(
            db,
            scope=TenantScope(tenant_a),
            record_type="expenses.receipt",
            record_id=record,
        )
    for statement in (
        "UPDATE mod_files.file_links SET record_id = gen_random_uuid()",
        "DELETE FROM mod_files.file_links",
        "SELECT * FROM mod_files.platform_file_links",
    ):
        with _session(app_url, tenant_a) as db:
            with pytest.raises(DBAPIError, match="permission denied"):
                db.execute(text(statement))
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        forced = conn.execute(
            text(
                "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                "WHERE oid = 'mod_files.file_links'::regclass"
            )
        ).scalar()
        assert forced
        registry = NamespaceRegistry.from_manifests(
            [files, expenses],
            module_planes=(ModulePlaneSelection(module="files", planes=BOTH),),
        )
        assert audit_live_schemas(conn, registry) == ()
    engine.dispose()


def test_tenant_only_installs_no_platform_link_table_and_downgrades(scratch) -> None:
    from alembic import command

    admin_url, _ = scratch((ModulePlane.TENANT,))
    engine = create_engine(admin_url)
    query = text("SELECT to_regclass(:name) IS NOT NULL")
    with engine.connect() as conn:
        assert conn.execute(query, {"name": "mod_files.file_links"}).scalar()
        assert not conn.execute(
            query, {"name": "mod_files.platform_file_links"}
        ).scalar()
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    command.downgrade(_config((ModulePlane.TENANT,)), "fi_0002_selectable_planes")
    with engine.connect() as conn:
        assert not conn.execute(query, {"name": "mod_files.file_links"}).scalar()
        assert conn.execute(query, {"name": "mod_files.stored_files"}).scalar()
    engine.dispose()


def test_a_claim_uses_a_stored_receipt_as_the_online_role(scratch) -> None:
    admin_url, app_url = scratch(BOTH)
    tenant = _tenant(admin_url)
    claimant = uuid.uuid4()
    file_id = _file(app_url, tenant, claimant)
    scope = TenantScope(tenant)
    with _session(app_url, tenant) as db:
        db.add(
            Party(
                id=claimant,
                tenant_id=tenant,
                party_type=PartyType.person,
                display_name="Ada",
            )
        )
        db.flush()
        db.add(PartyPerson(party_id=claimant, first_name="Ada", last_name="L"))
        db.flush()
        category = create_category(
            db, scope=scope, command=CreateCategory(code="FUEL", name="Fuel")
        )
        lines = [
            ClaimLineDraft(
                category_id=category.id,
                description="Diesel",
                claimed_amount=Decimal("10.00"),
                expense_date=date(2026, 12, 20),
            )
        ]
        claim = create_claim(
            db,
            scope=scope,
            command=CreateClaim(
                reference="CLM-1",
                claimant_party_id=claimant,
                purpose="Fuel",
                claim_date=date(2026, 12, 22),
                currency_code="NGN",
                lines=lines,
            ),
            actor_reference="person:ada",
            recorded_at=NOW,
        )
        receipt = attach_stored_receipt(
            db,
            scope=scope,
            command=AttachStoredReceipt(
                claim_line_id=claim.lines[0].id, file_id=file_id
            ),
            actor_party_id=claimant,
            actor_reference="person:ada",
            recorded_at=NOW,
        )
        assert receipt.sha256 == "0" * 64
        with pytest.raises(FileInUse):
            _delete(db, tenant, file_id)
        revise_claim(
            db,
            scope=scope,
            claim_id=claim.id,
            command=ReviseClaim(
                purpose="Fuel again", claim_date=date(2026, 12, 22), lines=lines
            ),
        )
        assert _delete(db, tenant, file_id).state == "deletion_pending"
        db.commit()


def test_the_uploader_column_is_empty_for_files_that_predate_it(scratch) -> None:
    from alembic import command

    admin_url, app_url = scratch(BOTH)
    tenant = _tenant(admin_url)
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    command.downgrade(_config(BOTH), "fi_0003_file_links")
    file_id = uuid.uuid4()
    with _session(app_url, tenant) as db:
        db.execute(
            text(
                "INSERT INTO mod_files.stored_files (id, tenant_id, provider_code, "
                "storage_key, original_filename, size_bytes, declared_media_type, "
                "detected_media_type, checksum_sha256, state) VALUES (:id, :t, "
                "'memory', :key, 'old.pdf', 9, 'application/pdf', "
                "'application/pdf', :digest, 'available')"
            ),
            {
                "id": file_id,
                "t": tenant,
                "key": f"tenants/{tenant}/files/{file_id}",
                "digest": f"sha256:{'0' * 64}",
            },
        )
        db.commit()
    command.upgrade(_config(BOTH), "heads")
    with _session(app_url, tenant) as db:
        with pytest.raises(UploaderUnknown):
            require_uploader(
                db,
                scope=TenantScope(tenant),
                file_id=file_id,
                person_id=uuid.uuid4(),
            )
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        columns = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.columns WHERE "
                "table_schema = 'mod_files' AND column_name = 'uploaded_by'"
            )
        ).scalar()
        assert columns == 2
    engine.dispose()
