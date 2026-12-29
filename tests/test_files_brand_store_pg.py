"""B5 on PostgreSQL: the brand file class under row-level security, as ``app_user``.

SQLite cannot show tenant isolation. These drive ``DeclaredFileStore`` through the
online role against a scratch database migrated with the real lineage.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from typing import IO

import pytest
from dotmac_files.contracts import ForeignScopeFile, StoredFileNotFound
from dotmac_files.providers import StorageProvider
from dotmac_files.store import DeclaredFileStore
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.file_use_support import LOGO_USE, PNG, declared
from tests.test_files_isolation import (  # noqa: F401
    _seed_two_tenants,
    migrated_scratch,
)


class MemoryProvider(StorageProvider):
    code = "memory"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(
        self,
        key: str,
        content: IO[bytes],
        *,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        self.objects[key] = content.read()

    def open(self, key: str) -> io.BytesIO:
        return io.BytesIO(self.objects[key])

    def exists(self, key: str) -> bool:
        return key in self.objects

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def list(self, prefix: str):
        return ()


@pytest.fixture(autouse=True)
def _logo_use() -> Iterator[None]:
    with declared(LOGO_USE):
        yield


def _session(app_user_url: str, bound: uuid.UUID | None) -> Iterator[Session]:
    engine = create_engine(app_user_url)
    session = Session(engine)
    try:
        if bound is not None:
            session.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(bound)},
            )
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def _save(store: DeclaredFileStore, db: Session, tenant: uuid.UUID) -> uuid.UUID:
    return store.save(
        db,
        scope=TenantScope(tenant),
        filename="logo.png",
        media_type="image/png",
        chunks=[PNG],
    )


def test_a_tenant_saves_and_reads_back_its_own_logo(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    admin_url, app_url = migrated_scratch
    a, _ = _seed_two_tenants(admin_url)
    store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
    for db in _session(app_url, a):
        file_id = _save(store, db, a)
        db.flush()
        target = store.read_target(db, scope=TenantScope(a), file_ref=file_id)
        verified = store.read_checked(scope=TenantScope(a), target=target)
        assert verified.content == PNG


def test_another_tenant_cannot_read_the_file_even_naming_the_owner_scope(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    admin_url, app_url = migrated_scratch
    a, b = _seed_two_tenants(admin_url)
    store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
    for db in _session(app_url, a):
        file_id = _save(store, db, a)
        db.commit()
    for db in _session(app_url, b):
        # the right id, asked as tenant B: not found
        with pytest.raises(StoredFileNotFound):
            store.read_target(db, scope=TenantScope(b), file_ref=file_id)
        # the connection is bound to B, so even a request in A's name sees nothing
        with pytest.raises(StoredFileNotFound):
            store.read_target(db, scope=TenantScope(a), file_ref=file_id)
        # and the table itself shows B nothing of A's
        rows = db.execute(
            text("SELECT tenant_id FROM mod_files.stored_files")
        ).scalars()
        assert a not in set(rows)


def test_saving_in_another_tenants_name_is_refused_by_the_database(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    admin_url, app_url = migrated_scratch
    a, b = _seed_two_tenants(admin_url)
    provider = MemoryProvider()
    store = DeclaredFileStore(provider, LOGO_USE.code)
    for db in _session(app_url, b):
        with pytest.raises(DBAPIError):
            _save(store, db, a)  # staged as A on a connection bound to B
            db.flush()


def test_without_a_bound_tenant_nothing_is_saved_or_found(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    admin_url, app_url = migrated_scratch
    a, _ = _seed_two_tenants(admin_url)
    store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
    for db in _session(app_url, None):
        with pytest.raises(DBAPIError):
            _save(store, db, a)
            db.flush()
    for db in _session(app_url, None):
        with pytest.raises(StoredFileNotFound):
            store.read_target(db, scope=TenantScope(a), file_ref=uuid.uuid4())


def test_the_platform_plane_is_closed_to_brand_files(
    migrated_scratch: tuple[str, str],  # noqa: F811
) -> None:
    from dotmac_kernel.cache import PlatformScope

    _, app_url = migrated_scratch
    store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
    for db in _session(app_url, None):
        with pytest.raises(ForeignScopeFile):
            store.save(
                db,
                scope=PlatformScope(),
                filename="logo.png",
                media_type="image/png",
                chunks=[PNG],
            )
