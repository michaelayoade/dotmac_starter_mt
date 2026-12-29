"""PostgreSQL proofs for the issued-document register.

The reference assembly installs none of ``document_rendering``, ``files`` or
``numbering``, so their lineages are composed in a scratch database, and the
register's two ports are filled with the real modules' public functions.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import dotmac_files
import pytest
from dotmac_document_rendering import (
    IssueError,
    IssueRequest,
    MadePdf,
    issue_document,
    list_issued_documents,
    reprint_document,
)
from dotmac_document_rendering.manifest import module as rendering
from dotmac_files import (
    FileInUse,
    FilePolicy,
    LocalDiskStorageProvider,
    attach_file,
    prepare_upload,
    read_verified,
    request_deletion,
    stage_file,
    verified_read_target,
)
from dotmac_files.manifest import module as files_module
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.migrations.catalog import audit_live_schemas
from dotmac_kernel.namespaces import NamespaceRegistry
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_numbering import allocate, configure_series
from dotmac_numbering.manifest import module as numbering
from dotmac_numbering.service import SeriesConfiguration
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

HOLDS = hasattr(dotmac_files, "place_hold")
ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
VERSIONS = [
    PACKAGES / "dotmac-kernel/src/dotmac_kernel/migrations/versions",
    ROOT / "alembic/versions",
    Path(dotmac_files.__file__).parent / "migrations/versions",
    PACKAGES / "dotmac-numbering/src/dotmac_numbering/migrations/versions",
    PACKAGES
    / "dotmac-document-rendering/src/dotmac_document_rendering/migrations/versions",
]
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
PDF_POLICY = FilePolicy(
    max_bytes=1024 * 1024,
    allowed_extensions=frozenset({".pdf"}),
    allowed_media_types=frozenset({"application/pdf"}),
)


def _superuser_url() -> str:
    url = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — the register needs PostgreSQL")
    return url


def _url_for(base_url: str, dbname: str, *, user: str | None = None) -> str:
    scheme_userhost, _, _ = base_url.rpartition("/")
    if user is not None:
        scheme, _, userhost = scheme_userhost.partition("://")
        scheme_userhost = f"{scheme}://{user}@{userhost.rpartition('@')[2]}"
    return f"{scheme_userhost}/{dbname}"


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    from alembic.config import Config

    from alembic import command

    superuser = _superuser_url()
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    name = f"issued_{uuid.uuid4().hex[:12]}"
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
        with setup.connect() as conn:
            conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
            conn.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
        setup.dispose()
        admin_url = _url_for(superuser, name, user="app_admin")
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "alembic"))
        config.set_main_option("version_locations", " ".join(map(str, VERSIONS)))
        config.attributes["module_plane_selections"] = (
            ModulePlaneSelection(module="files", planes=(ModulePlane.TENANT,)),
            ModulePlaneSelection(module="numbering", planes=(ModulePlane.TENANT,)),
        )
        command.upgrade(config, "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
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


class ComposedFiles:
    """The register's files port over the files module's own functions."""

    def __init__(self, root: Path) -> None:
        self.provider = LocalDiskStorageProvider(root)

    def save(self, db, *, scope, filename, media_type, chunks):
        prepared = prepare_upload(
            self.provider,
            scope=scope,
            policy=PDF_POLICY,
            original_filename=filename,
            declared_media_type=media_type,
            chunks=chunks,
        )
        return stage_file(db, prepared=prepared).id

    def place_hold(self, db, *, scope, file_id, reason, placed_by, now):
        if HOLDS:
            dotmac_files.place_hold(
                db,
                scope=scope,
                file_id=file_id,
                reason=reason,
                placed_by=placed_by,
                now=now,
            )
        else:  # a files module without holds: only its deletion rule is kept
            attach_file(
                db,
                scope=scope,
                file_id=file_id,
                record_type="document_rendering.issued",
                record_id=uuid.uuid4(),
                now=now,
            )

    def read_target(self, db, *, scope, file_ref):
        return verified_read_target(db, scope=scope, file_ref=file_ref)

    def read_checked(self, *, scope, target):
        return read_verified(
            self.provider,
            scope=scope,
            target=target,
            limit=PDF_POLICY.max_bytes,
            allowed_media_types=PDF_POLICY.allowed_media_types,
        )


def _made(body: bytes) -> MadePdf:
    payload = b"%PDF-1.7\n" + body
    return MadePdf(payload, 1, f"sha256:{hashlib.sha256(payload).hexdigest()}")


def _request(key: str, record: uuid.UUID, version: str = "1") -> IssueRequest:
    return IssueRequest(
        request_key=key,
        record_type="expenses.claim",
        record_id=record,
        template_code="claim",
        template_version=version,
        issued_by=uuid.uuid4(),
        issued_at=NOW,
        filename="claim.pdf",
    )


def _numbering(db: Session, scope: TenantScope):
    configure_series(
        db,
        scope=scope,
        configuration=SeriesConfiguration(series_code="docs", prefix="D"),
    )

    return _next(db, scope)


def _next(db: Session, scope: TenantScope):
    def next_number() -> str:
        return allocate(
            db,
            scope=scope,
            series_code="docs",
            reference_date=date(2026, 12, 22),
            idempotency_key=str(uuid.uuid4()),
        ).formatted_number

    return next_number


def test_issue_once_then_reprint_the_identical_file(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope, record = TenantScope(tenant), uuid.uuid4()
    files = ComposedFiles(tmp_path)
    rendered: list[str | None] = []

    def render(number):
        rendered.append(number)
        return _made(str(number).encode())

    with _session(app_url, tenant) as db:
        number = _numbering(db, scope)
        first = issue_document(
            db,
            scope=scope,
            request=_request("a", record),
            render=render,
            files=files,
            number=number,
        )
        db.commit()
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )
        again = issue_document(
            db,
            scope=scope,
            request=_request("a", record),
            render=render,
            files=files,
            number=number,
        )
        assert again.id == first.id
        assert rendered == [first.number]
        assert (
            reprint_document(db, scope=scope, document_id=first.id, files=files)
            == b"%PDF-1.7\n" + str(first.number).encode()
        )
        assert [row.id for row in list_issued_documents(db, scope=scope)] == [first.id]
        with pytest.raises(IssueError, match="different document"):
            issue_document(
                db,
                scope=scope,
                request=_request("a", record, version="2"),
                render=render,
                files=files,
            )
        refusals = (FileInUse, getattr(dotmac_files, "FileHeld", FileInUse))
        with pytest.raises(refusals):
            request_deletion(db, scope=scope, file_id=first.file_id, now=NOW)


def test_changed_bytes_are_not_reprinted(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope = TenantScope(tenant)
    files = ComposedFiles(tmp_path)

    class Swapped(ComposedFiles):
        def read_checked(self, *, scope, target):
            return type("Other", (), {"content": b"%PDF-other"})()

    with _session(app_url, tenant) as db:
        issued = issue_document(
            db,
            scope=scope,
            request=_request("b", uuid.uuid4()),
            render=lambda number: _made(b"one"),
            files=files,
        )
        assert issued.number is None
        with pytest.raises(IssueError) as refused:
            reprint_document(
                db, scope=scope, document_id=issued.id, files=Swapped(tmp_path)
            )
    assert refused.value.code == "fingerprint_mismatch"


def test_it_keeps_what_it_was_made_from(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope, record = TenantScope(tenant), uuid.uuid4()
    files = ComposedFiles(tmp_path)
    said = replace(_request("s", record), source_version="7", approval_ref="a-1")

    with _session(app_url, tenant) as db:
        issued = issue_document(
            db,
            scope=scope,
            request=said,
            render=lambda number: _made(b"one"),
            files=files,
        )
        assert (issued.source_version, issued.approval_ref) == ("7", "a-1")
        with pytest.raises(IssueError, match="different document"):
            issue_document(
                db,
                scope=scope,
                request=replace(said, source_version="8"),
                render=lambda number: _made(b"two"),
                files=files,
            )


def test_what_was_not_said_then_is_the_same_document(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope, record = TenantScope(tenant), uuid.uuid4()
    files = ComposedFiles(tmp_path)
    before = _request("u", record)

    with _session(app_url, tenant) as db:
        first, second = (
            issue_document(
                db,
                scope=scope,
                request=request,
                render=lambda number: _made(b"one"),
                files=files,
            )
            for request in (
                before,
                replace(before, source_version="7", approval_ref="a-1"),
            )
        )
        assert first.id == second.id
        assert second.source_version is None


def test_the_register_is_tenant_isolated_and_add_only(database, tmp_path) -> None:
    admin_url, app_url = database
    owner, other = _tenant(admin_url), _tenant(admin_url)
    with _session(app_url, owner) as db:
        issue_document(
            db,
            scope=TenantScope(owner),
            request=_request("c", uuid.uuid4()),
            render=lambda number: _made(b"c"),
            files=ComposedFiles(tmp_path),
        )
        db.commit()
    with _session(app_url, other) as db:
        count = text("SELECT count(*) FROM mod_docrender.issued_documents")
        assert db.execute(count).scalar() == 0
    for statement in (
        "UPDATE mod_docrender.issued_documents SET number = 'x'",
        "DELETE FROM mod_docrender.issued_documents",
        "TRUNCATE mod_docrender.issued_documents",
    ):
        with _session(app_url, owner) as db, pytest.raises(DBAPIError) as denied:
            db.execute(text(statement))
        assert "permission denied" in str(denied.value)


def test_the_live_schema_matches_the_manifest(database) -> None:
    admin_url, _ = database
    engine = create_engine(admin_url)
    with engine.connect() as conn:
        registry = NamespaceRegistry.from_manifests(
            (rendering, files_module, numbering),
            module_planes=(
                ModulePlaneSelection(module="files", planes=(ModulePlane.TENANT,)),
                ModulePlaneSelection(module="numbering", planes=(ModulePlane.TENANT,)),
            ),
        )
        assert audit_live_schemas(conn, registry) == ()
    engine.dispose()


@pytest.mark.skipif(not HOLDS, reason="needs dotmac-files holds (local/files-reports)")
def test_releasing_links_does_not_free_an_issued_file(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope = TenantScope(tenant)
    with _session(app_url, tenant) as db:
        issued = issue_document(
            db,
            scope=scope,
            request=_request("held", uuid.uuid4()),
            render=lambda number: _made(b"held"),
            files=ComposedFiles(tmp_path),
        )
        # What anyone who may release links could do to a link-only hold.
        dotmac_files.release_file_link(
            db,
            scope=scope,
            file_id=issued.file_id,
            record_type="document_rendering.issued",
            record_id=issued.id,
            now=NOW,
        )
        with pytest.raises(dotmac_files.FileHeld):
            request_deletion(db, scope=scope, file_id=issued.file_id, now=NOW)


def test_rendering_does_not_hold_the_number_series(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope = TenantScope(tenant)
    with _session(app_url, tenant) as db:
        _numbering(db, scope)
        db.commit()

    def taken_elsewhere() -> str:
        with _session(app_url, tenant) as other:
            other.execute(text("SET lock_timeout = '2s'"))
            value = allocate(
                other,
                scope=scope,
                series_code="docs",
                reference_date=date(2026, 12, 22),
                idempotency_key=str(uuid.uuid4()),
            ).formatted_number
            other.commit()
            return value

    seen: list[str | None] = []
    others: list[str] = []

    def render(value):
        seen.append(value)
        if not others:
            others.append(taken_elsewhere())
        return _made(str(value).encode())

    with _session(app_url, tenant) as db:
        issued = issue_document(
            db,
            scope=scope,
            request=_request("busy", uuid.uuid4()),
            render=render,
            files=ComposedFiles(tmp_path),
            number=_next(db, scope),
        )
        taken = issued.number
        db.commit()

    assert seen == [others[0], taken]
    assert taken != others[0]


def test_a_failed_render_leaves_no_gap(database, tmp_path) -> None:
    admin_url, app_url = database
    tenant = _tenant(admin_url)
    scope = TenantScope(tenant)

    def broken(value):
        raise RuntimeError("no engine")

    with _session(app_url, tenant) as db:
        number = _numbering(db, scope)
        with pytest.raises(RuntimeError):
            issue_document(
                db,
                scope=scope,
                request=_request("fails", uuid.uuid4()),
                render=broken,
                files=ComposedFiles(tmp_path),
                number=number,
            )
        db.commit()  # a caller that carries on must not have used a number
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )
        assert number().endswith("000001")
