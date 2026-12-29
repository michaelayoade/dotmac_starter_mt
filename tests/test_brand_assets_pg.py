# ruff: noqa: E501
"""The public brand addresses end to end on PostgreSQL: the real file store, the
real brand pages' save, row-level security on, the online role.

Two tenants on two hosts: each sees only its own logo and stylesheet, and a
brand that points at another tenant's file serves nothing.
"""

from __future__ import annotations

import io
import os
import struct
import uuid
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import IO

import pytest
from dotmac_brand_profiles import BrandDefaults, brand_source, module, pages
from dotmac_brand_profiles.assets import BrandAssetBinding, build_public_router
from dotmac_files.providers import StorageProvider
from dotmac_files.store import DeclaredFileStore
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.brand_identity import LOGO_PATH, THEME_PATH
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import get_db
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.file_use_support import LOGO_USE, declared
from tests.test_brand_profiles_dual_plane_isolation import BRAND_VERSIONS
from tests.test_files_isolation import (
    ASSEMBLY_VERSIONS,
    FILES_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    _url_for,
)

BOTH = (ModulePlane.TENANT, ModulePlane.PLATFORM)
SRC = brand_source(product_defaults=BrandDefaults(display_name="Product Co"))


@pytest.fixture(autouse=True)
def _logo_use() -> Iterator[None]:
    with declared(LOGO_USE):
        yield


def _png(shade: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" + bytes([shade]) * 3))
        + chunk(b"IEND", b"")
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


@contextmanager
def world() -> Iterator[dict]:
    from alembic import command
    from alembic.config import Config

    superuser = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    assert superuser, "TEST_MIGRATION_DATABASE_URL is required"
    name = f"brandassets_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as conn:
        conn.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        conn.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        for role in ("app_user", "platform_api"):
            conn.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}'))
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
    admin_url = _url_for(superuser, name, user="app_admin")
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations",
        f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {BRAND_VERSIONS} {FILES_VERSIONS}",
    )
    cfg.attributes["module_plane_selections"] = (
        ModulePlaneSelection(module="brand_profiles", planes=BOTH),
        ModulePlaneSelection(module="files", planes=BOTH),
    )
    os.environ["MIGRATION_DATABASE_URL"] = admin_url
    engine = create_engine(_url_for(superuser, name, user="app_user"))
    try:
        command.upgrade(cfg, "heads")
        with setup.begin() as conn:
            tenants = {}
            for tag in ("alpha", "bravo"):
                tid = uuid.uuid4()
                conn.execute(
                    text(
                        "INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, :n)"
                    ),
                    {"i": tid, "s": f"{tag}-{tid.hex[:8]}", "n": tag},
                )
                tenants[tag] = tid
        yield {"engine": engine, "tenants": tenants, "setup": setup}
    finally:
        engine.dispose()
        setup.dispose()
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


class _Tenant:
    def __init__(self, id):
        self.id = id


def _bound(engine, tenant: uuid.UUID) -> Session:
    session = Session(engine)
    session.execute(
        text("SELECT set_config('app.current_tenant', :t, false)"), {"t": str(tenant)}
    )
    return session


def _client(w, store) -> TestClient:
    hosts = {
        "alpha.example.test": w["tenants"]["alpha"],
        "bravo.example.test": w["tenants"]["bravo"],
    }
    app = FastAPI()

    @app.middleware("http")
    async def host_tenant(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host in hosts:
            request.state.tenant = _Tenant(hosts[host])
        return await call_next(request)

    def one_session(request: Request):
        tenant = getattr(request.state, "tenant", None)
        session = _bound(w["engine"], tenant.id) if tenant else Session(w["engine"])
        try:
            yield session
        finally:
            session.close()

    app.include_router(
        build_public_router(
            SRC,
            binding=BrandAssetBinding(
                store, scope_for=TenantScope, release=lambda db: db.rollback()
            ),
        )
    )
    app.dependency_overrides[get_db] = one_session
    return TestClient(app, raise_server_exceptions=False)


def _brand(w, store, tag, shade, colour):
    """A brand as publishing leaves it: picture first, then the version."""
    from dotmac_brand_profiles import (
        ProfileFields,
        UpsertTenantProfileCommand,
        upsert_tenant_profile,
    )

    tenant = w["tenants"][tag]
    session = _bound(w["engine"], tenant)
    try:
        logo = store.save(
            session,
            scope=TenantScope(tenant),
            filename="logo.png",
            media_type="image/png",
            chunks=[_png(shade)],
        )
        upsert_tenant_profile(
            session,
            UpsertTenantProfileCommand(
                command_id=uuid.uuid4().hex,
                tenant_id=tenant,
                scope_type="tenant",
                profile_code=pages.PRIMARY_PROFILE_CODE,
                fields=ProfileFields(
                    display_name=tag.title(),
                    primary_hex=colour,
                    logo_file_ref=str(logo),
                ),
                saved_by="alice",
                activate_on_create=True,
            ),
        )
        session.commit()
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _audit(kept_catalogues: None) -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


A = {"headers": {"host": "alpha.example.test"}}
B = {"headers": {"host": "bravo.example.test"}}


def test_two_tenants_get_their_own_logo_and_stylesheet_under_row_security() -> None:
    with world() as w:
        store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
        _brand(w, store, "alpha", 10, "#1f4e8c")
        _brand(w, store, "bravo", 200, "#8c1f4e")
        client = _client(w, store)
        a, b = client.get(LOGO_PATH, **A), client.get(LOGO_PATH, **B)
        assert a.status_code == b.status_code == 200
        assert a.headers["content-type"] == b.headers["content-type"] == "image/png"
        assert a.content == _png(10) and b.content == _png(200)
        css_a, css_b = (
            client.get(THEME_PATH, **A).text.lower(),
            client.get(THEME_PATH, **B).text.lower(),
        )
        assert "1f4e8c" in css_a and "8c1f4e" not in css_a
        assert "8c1f4e" in css_b and "1f4e8c" not in css_b
        assert (
            client.get(LOGO_PATH, headers={"host": "stranger.example.test"}).status_code
            == 404
        )


def test_a_brand_pointing_at_another_tenants_file_serves_nothing() -> None:
    with world() as w:
        store = DeclaredFileStore(MemoryProvider(), LOGO_USE.code)
        _brand(w, store, "alpha", 10, "#1f4e8c")
        alpha_ref = pages.current_state  # noqa: F841 - placeholder to keep imports honest
        session = _bound(w["engine"], w["tenants"]["alpha"])
        ref = pages.current_state(session, w["tenants"]["alpha"]).values[
            "logo_file_ref"
        ]
        session.close()
        # plant the reference into bravo's brand (as a careless writer or a bad restore might)
        bravo = w["tenants"]["bravo"]
        session = _bound(w["engine"], bravo)
        from dotmac_brand_profiles import (
            ProfileFields,
            UpsertTenantProfileCommand,
            upsert_tenant_profile,
        )

        upsert_tenant_profile(
            session,
            UpsertTenantProfileCommand(
                command_id=uuid.uuid4().hex,
                tenant_id=bravo,
                scope_type="tenant",
                profile_code=pages.PRIMARY_PROFILE_CODE,
                fields=ProfileFields(display_name="Bravo"),
                saved_by="mallory",
                activate_on_create=True,
            ),
        )
        upsert_tenant_profile(
            session,
            UpsertTenantProfileCommand(
                command_id=uuid.uuid4().hex,
                tenant_id=bravo,
                scope_type="tenant",
                profile_code=pages.PRIMARY_PROFILE_CODE,
                fields=ProfileFields(logo_file_ref=ref),
                saved_by="mallory",
                expected_version=1,
            ),
        )
        session.commit()
        session.close()
        client = _client(w, store)
        assert client.get(LOGO_PATH, **A).status_code == 200
        assert client.get(LOGO_PATH, **B).status_code == 404
