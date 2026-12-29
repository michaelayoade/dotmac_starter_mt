# ruff: noqa: E501
"""The four public brand addresses (B6): open before sign-in, so refusals first."""

from __future__ import annotations

import struct
import uuid
import zlib
from collections.abc import Generator
from dataclasses import dataclass

import pytest
from dotmac_brand_profiles import (
    BrandDefaults,
    ProfileFields,
    UpsertTenantProfileCommand,
    brand_source,
    module,
    upsert_tenant_profile,
)
from dotmac_brand_profiles.assets import BrandAssetBinding, build_public_router
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.brand_identity import (
    ICON_PATH,
    LOGO_DARK_PATH,
    LOGO_PATH,
    THEME_PATH,
)
from dotmac_kernel.deps import get_db
from dotmac_kernel.models import Base
from dotmac_kernel.public_routes import PublicRouteError
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

SRC = brand_source(product_defaults=BrandDefaults(display_name="Product Co"))
ALPHA, BRAVO = uuid.uuid4(), uuid.uuid4()
PLATFORM = "platform.example.test"


def _png(colour: int = 0) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"\x00" + bytes([colour, colour, colour])
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@dataclass
class Stored:
    tenant: uuid.UUID
    media_type: str
    content: bytes


@dataclass
class Verified:
    media_type: str
    content: bytes


class FakeStore:
    """Fits `BrandFiles`: a tenant can read only its own files."""

    def __init__(self) -> None:
        self.files: dict[str, Stored] = {}
        self.reads: list[str] = []

    def add(self, tenant, media_type="image/png", content=None) -> str:
        ref = str(uuid.uuid4())
        self.files[ref] = Stored(tenant, media_type, content or _png())
        return ref

    def save(self, db, *, scope, filename, media_type, chunks, max_bytes=None):
        raise AssertionError("a public address never stores a file")

    def read_target(self, db, *, scope, file_ref):
        stored = self.files.get(str(file_ref))
        if stored is None or stored.tenant != scope:
            raise LookupError("not found")
        self.reads.append(str(file_ref))
        return (scope, str(file_ref))

    def read_checked(self, *, scope, target):
        stored = self.files[target[1]]
        return Verified(stored.media_type, stored.content)


@pytest.fixture(autouse=True)
def _audit() -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


@pytest.fixture
def db() -> Generator[Session, None, None]:
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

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


def _brand(db, tenant, **fields):
    pid = upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=uuid.uuid4().hex,
            tenant_id=tenant,
            scope_type="tenant",
            profile_code="brand",
            fields=ProfileFields(**{"display_name": "Acme", **fields}),
            saved_by="alice",
            activate_on_create=True,
        ),
    )
    db.commit()
    return pid


class _Tenant:
    def __init__(self, id):
        self.id = id


def _client(db, store, hosts):
    app = FastAPI()

    @app.middleware("http")
    async def host_tenant(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host in hosts:
            request.state.tenant = _Tenant(hosts[host])
        return await call_next(request)

    app.include_router(
        build_public_router(
            SRC,
            binding=BrandAssetBinding(
                store, scope_for=lambda tenant_id: tenant_id, release=lambda db: None
            ),
            platform_host=lambda: PLATFORM,
        )
    )
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def client(db, store):
    return _client(
        db, store, {"alpha.example.test": ALPHA, "bravo.example.test": BRAVO}
    )


A = {"headers": {"host": "alpha.example.test"}}
B = {"headers": {"host": "bravo.example.test"}}


def _current_version(db, tenant) -> int:
    return SRC.resolve(db, tenant).version


def test_the_four_addresses_are_the_kernels(client) -> None:
    assert (THEME_PATH, LOGO_PATH, LOGO_DARK_PATH, ICON_PATH) == (
        "/branding/theme.css",
        "/branding/logo",
        "/branding/logo-dark",
        "/branding/icon",
    )
    paths = {
        route.path
        for route in build_public_router(SRC).routes
        if getattr(route, "path", "").startswith("/branding")
    }
    assert paths == {
        THEME_PATH,
        LOGO_PATH,
        LOGO_DARK_PATH,
        ICON_PATH,
    }


def test_logo_dark_logo_and_icon_are_served_with_fixed_type_and_safe_headers(
    db, store, client
) -> None:
    _brand(
        db,
        ALPHA,
        logo_file_ref=store.add(ALPHA),
        dark_logo_file_ref=store.add(ALPHA, "image/webp", b"RIFFxxxxWEBP"),
        icon_file_ref=store.add(ALPHA, "image/jpeg", b"\xff\xd8\xff"),
    )
    for path, kind in (
        (LOGO_PATH, "image/png"),
        (LOGO_DARK_PATH, "image/webp"),
        (ICON_PATH, "image/jpeg"),
    ):
        got = client.get(path, **A)
        assert got.status_code == 200, path
        assert got.headers["content-type"] == kind
        assert got.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in got.headers["content-security-policy"]
        assert got.headers["vary"] == "Host"
    assert client.get(LOGO_PATH, **A).content == _png()


def test_a_public_address_never_accepts_a_file_number(db, store, client) -> None:
    mine = store.add(ALPHA, content=_png(1))
    theirs = store.add(BRAVO, content=_png(2))
    _brand(db, ALPHA, logo_file_ref=mine)
    for query in (
        f"?file={theirs}",
        f"?id={theirs}",
        f"?ref={mine}",
        f"?v=1&file={theirs}",
        f"?logo={theirs}",
        "?v=abc",
        "?v=1&v=2",
        f"?v={theirs}",
    ):
        assert client.get(LOGO_PATH + query, **A).status_code == 404, query
        assert client.get(THEME_PATH + query, **A).status_code == 404, query
    for path in (
        f"{LOGO_PATH}/{theirs}",
        f"{LOGO_PATH}/{mine}",
        f"/branding/file/{theirs}",
    ):
        assert client.get(path, **A).status_code == 404, path
    assert theirs not in store.reads
    assert client.get(LOGO_PATH, **A).content == _png(1)


def test_a_brand_pointing_at_another_tenants_file_serves_nothing(
    db, store, client
) -> None:
    _brand(db, ALPHA, logo_file_ref=store.add(BRAVO, content=_png(9)))
    assert client.get(LOGO_PATH, **A).status_code == 404


def test_two_tenants_never_share_a_logo_or_a_stylesheet(db, store, client) -> None:
    _brand(
        db,
        ALPHA,
        logo_file_ref=store.add(ALPHA, content=_png(1)),
        primary_hex="#1f4e8c",
    )
    _brand(
        db,
        BRAVO,
        logo_file_ref=store.add(BRAVO, content=_png(2)),
        primary_hex="#8c1f4e",
    )
    assert client.get(LOGO_PATH, **A).content != client.get(LOGO_PATH, **B).content
    css_a, css_b = client.get(THEME_PATH, **A).text, client.get(THEME_PATH, **B).text
    assert css_a != css_b
    assert "1f4e8c" in css_a.lower() and "8c1f4e" not in css_a.lower()


def test_another_host_is_404_and_only_the_platform_host_gets_an_empty_stylesheet(
    db, store, client
) -> None:
    _brand(db, ALPHA, logo_file_ref=store.add(ALPHA), primary_hex="#1f4e8c")
    stranger = {"headers": {"host": "stranger.example.test"}}
    assert client.get(LOGO_PATH, **stranger).status_code == 404
    assert client.get(ICON_PATH, **stranger).status_code == 404
    assert client.get(THEME_PATH, **stranger).status_code == 404
    platform = {"headers": {"host": PLATFORM}}
    css = client.get(THEME_PATH, **platform)
    assert (
        css.status_code == 200
        and "unavailable" in css.text
        and "1f4e8c" not in css.text
    )
    assert client.get(LOGO_PATH, **platform).status_code == 404


def test_svg_and_any_unlisted_type_is_never_served(db, store, client) -> None:
    for kind in ("image/svg+xml", "text/html", "application/octet-stream", "image/gif"):
        _brand_ref = store.add(ALPHA, kind, b"<svg onload=alert(1)>")
        _brand(db, ALPHA, logo_file_ref=_brand_ref) if kind == "image/svg+xml" else None
    assert client.get(LOGO_PATH, **A).status_code == 404
    # every other type the same, on a new brand version
    for kind in ("text/html", "application/octet-stream", "image/gif"):
        ref = store.add(ALPHA, kind, b"x")
        head = db.execute(text("select 1")).scalar()  # keep the session alive
        assert head == 1
        _save_again(db, ref)
        assert client.get(LOGO_PATH, **A).status_code == 404, kind


def _save_again(db, ref):
    from dotmac_brand_profiles import BrandProfile
    from sqlalchemy import select

    head = db.execute(
        select(BrandProfile).where(BrandProfile.tenant_id == ALPHA)
    ).scalar_one()
    upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=uuid.uuid4().hex,
            tenant_id=ALPHA,
            scope_type="tenant",
            profile_code="brand",
            fields=ProfileFields(logo_file_ref=ref),
            saved_by="alice",
            expected_version=head.record_version,
        ),
    )
    db.commit()


def test_a_missing_brand_or_slot_is_404_not_a_default_image(db, store, client) -> None:
    assert client.get(LOGO_PATH, **A).status_code == 404
    _brand(db, ALPHA)
    assert client.get(ICON_PATH, **A).status_code == 404


def test_a_store_failure_is_404_with_nothing_said(db, store, client) -> None:
    _brand(db, ALPHA, logo_file_ref=str(uuid.uuid4()))
    got = client.get(LOGO_PATH, **A)
    assert got.status_code == 404
    assert "alpha" not in got.text.lower() and "uuid" not in got.text.lower()


def test_the_stylesheet_is_made_only_from_checked_colours(db, store, client) -> None:
    _brand(db, ALPHA, primary_hex="#1f4e8c", accent_hex="#b3541e")
    got = client.get(THEME_PATH, **A)
    assert got.headers["content-type"].startswith("text/css")
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "{" in got.text and "url(" not in got.text and "@import" not in got.text
    # a stored value that is not a colour (written around the checks) is never echoed
    db.execute(
        text(
            "update mod_brand.brand_profile_versions set primary_hex = 'red;}body{display:none'"
        )
    )
    db.commit()
    bad = client.get(THEME_PATH, **A)
    assert (
        bad.status_code == 200
        and "display:none" not in bad.text
        and "unavailable" in bad.text
    )


def test_links_carry_the_version_and_only_the_current_one_is_cached_for_a_year(
    db, store, client
) -> None:
    _brand(db, ALPHA, logo_file_ref=store.add(ALPHA))
    version = _current_version(db, ALPHA)
    now = client.get(f"{LOGO_PATH}?v={version}", **A)
    assert "immutable" in now.headers["cache-control"]
    stale = client.get(f"{LOGO_PATH}?v={version - 1}", **A)
    assert (
        stale.status_code == 200 and "must-revalidate" in stale.headers["cache-control"]
    )
    assert "immutable" not in client.get(LOGO_PATH, **A).headers["cache-control"]
    # the tag says which file, not how often the brand row was saved
    assert client.get(LOGO_PATH, **A).headers["etag"].endswith('-logo"')


def test_a_new_brand_version_is_a_new_link_and_a_new_logo(db, store, client) -> None:
    ref_old = store.add(ALPHA, content=_png(1))
    _brand(db, ALPHA, logo_file_ref=ref_old)
    before = _current_version(db, ALPHA)
    old = client.get(LOGO_PATH, **A)
    assert old.content == _png(1)
    _save_again(db, ref_old)
    assert client.get(LOGO_PATH, **A).headers["etag"] == old.headers["etag"]
    _save_again(db, store.add(ALPHA, content=_png(5)))
    assert _current_version(db, ALPHA) > before
    new = client.get(LOGO_PATH, **A)
    assert new.content == _png(5) and new.headers["etag"] != old.headers["etag"]


# ── Review fixes (B6) ───────────────────────────────────────────────────────


def test_the_product_default_is_never_cached_for_a_year(client) -> None:
    """Version 0 names no saved change; a year-long cache would pin the product
    default in browsers after a deploy changes it."""
    got = client.get(f"{THEME_PATH}?v=0", **A)
    assert got.status_code == 200
    control = got.headers["cache-control"]
    assert "immutable" not in control and "31536000" not in control


def test_a_matching_tag_answers_304_without_reading_the_file(db, store, client) -> None:
    _brand(db, ALPHA, logo_file_ref=store.add(ALPHA))
    first = client.get(LOGO_PATH, **A)
    assert first.status_code == 200
    reads = len(store.reads)
    again = client.get(
        LOGO_PATH, headers={**A["headers"], "if-none-match": first.headers["etag"]}
    )
    assert again.status_code == 304 and again.content == b""
    assert len(store.reads) == reads  # the file was not read again
    assert again.headers["x-content-type-options"] == "nosniff"
    other = client.get(
        LOGO_PATH, headers={**A["headers"], "if-none-match": '"1-other"'}
    )
    assert other.status_code == 200


def test_the_stylesheet_answers_304_for_its_own_tag(db, client) -> None:
    _brand(db, ALPHA, primary_hex="#1f4e8c")
    first = client.get(THEME_PATH, **A)
    again = client.get(
        THEME_PATH, headers={**A["headers"], "if-none-match": first.headers["etag"]}
    )
    assert again.status_code == 304


def test_the_release_step_has_no_do_nothing_default(store) -> None:
    with pytest.raises(TypeError):
        BrandAssetBinding(store, scope_for=lambda tenant_id: tenant_id)  # type: ignore[call-arg]


def test_a_badly_stored_colour_or_address_never_breaks_the_reader(db) -> None:
    pid = _brand(db, ALPHA, primary_hex="#1f4e8c", support_url="https://example.test")
    db.execute(
        text(
            "UPDATE mod_brand.brand_profile_versions SET primary_hex = '#abc', "
            "accent_hex = 'red', support_url = 'javascript:alert(1)'"
        )
    )
    db.commit()
    assert pid
    brand = SRC.resolve(db, ALPHA)  # does not raise
    assert brand.primary_color is None and brand.accent_color is None
    assert brand.support_web is None


def test_the_stylesheet_is_kept_a_year_only_for_the_link_that_names_the_saved_version(
    db, client
) -> None:
    _brand(db, ALPHA, primary_hex="#1f4e8c")
    current = _current_version(db, ALPHA)
    named = client.get(f"{THEME_PATH}?v={current}", **A)
    assert named.status_code == 200 and named.headers["etag"]
    assert "immutable" in named.headers["cache-control"]
    other = client.get(f"{THEME_PATH}?v={current + 1}", **A)
    assert "immutable" not in other.headers["cache-control"]
    unversioned = client.get(THEME_PATH, **A)
    assert "immutable" not in unversioned.headers["cache-control"]


def test_an_unreadable_stored_web_address_does_not_break_the_reader(db) -> None:
    _brand(db, ALPHA, support_url="https://example.test")
    db.execute(
        text("UPDATE mod_brand.brand_profile_versions SET support_url = 'http://[x'")
    )
    db.commit()
    assert SRC.resolve(db, ALPHA).support_web is None


# ── HEAD and the module's own declaration ───────────────────────────────────


@pytest.mark.parametrize("path", [THEME_PATH, LOGO_PATH])
def test_head_has_the_same_status_and_headers_and_no_body(
    db, store, client, path
) -> None:
    _brand(db, ALPHA, primary_hex="#1f4e8c", logo_file_ref=store.add(ALPHA))
    got = client.get(path, **A)
    head = client.head(path, **A)
    assert head.status_code == got.status_code == 200
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(got.content)
    for name in (
        "content-type",
        "etag",
        "cache-control",
        "x-content-type-options",
        "content-security-policy",
    ):
        assert head.headers[name] == got.headers[name], name


def test_head_for_another_host_is_404_like_get(client) -> None:
    assert (
        client.head(LOGO_PATH, headers={"host": "stranger.example.test"}).status_code
        == 404
    )


def test_the_module_declares_exactly_the_four_public_paths() -> None:
    from dotmac_brand_profiles import module as brand_module
    from dotmac_brand_profiles.assets import PUBLIC_PATHS
    from dotmac_kernel.public_routes import plan_public_routes

    assert PUBLIC_PATHS == {THEME_PATH, LOGO_PATH, LOGO_DARK_PATH, ICON_PATH}
    plan = plan_public_routes(
        [brand_module], PUBLIC_PATHS, production=True, trusted_proxies_declared=True
    )
    assert plan.paths == PUBLIC_PATHS and plan.platform_paths == {THEME_PATH}
    with pytest.raises(PublicRouteError, match="has not opted in"):
        plan_public_routes(
            [brand_module], (), production=False, trusted_proxies_declared=True
        )


def test_the_declared_router_reads_the_app_not_a_fixed_source(db, store) -> None:
    from dotmac_brand_profiles import module as brand_module
    from dotmac_kernel.public_routes import (
        mount_public_routes,
        plan_public_routes,
        verify_public_routes,
    )

    _brand(db, ALPHA, primary_hex="#1f4e8c", logo_file_ref=store.add(ALPHA))
    plan = plan_public_routes(
        [brand_module],
        set(plan_paths()),
        production=False,
        trusted_proxies_declared=True,
    )
    app = FastAPI()

    @app.middleware("http")
    async def host_tenant(request: Request, call_next):
        request.state.tenant = (
            _Tenant(ALPHA)
            if request.headers.get("host", "").startswith("alpha")
            else None
        )
        return await call_next(request)

    mount_public_routes(app, plan)
    verify_public_routes(app, plan)
    app.state.brand_source = SRC
    app.state.brand_files = BrandAssetBinding(
        store, scope_for=lambda t: t, release=lambda d: None
    )
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get(LOGO_PATH, **A).status_code == 200
    assert "1f4e8c" in client.get(THEME_PATH, **A).text.lower()
    assert client.get(LOGO_PATH, headers={"host": "x.example.test"}).status_code == 404
    # no binding on the app: pictures are not served, the stylesheet still is
    del app.state.brand_files
    assert client.get(LOGO_PATH, **A).status_code == 404
    assert client.get(THEME_PATH, **A).status_code == 200


def plan_paths():
    from dotmac_brand_profiles.assets import PUBLIC_PATHS

    return PUBLIC_PATHS
