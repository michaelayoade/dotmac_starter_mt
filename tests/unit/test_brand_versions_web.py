"""The brand on the versions pages, through the real surface mount.

Authorisation is a stub (the permission decision itself is proven elsewhere);
everything else is real: the surface mount, the shared parts, the CSRF
middleware, the draft, publishing and the history.
"""

from __future__ import annotations

import importlib
import re
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from dotmac_brand_profiles.assets import BrandAssetBinding
from dotmac_kernel import record_versions, web_deps
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import Base
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    BrowserCapabilityProvision,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebSurfaceRegistry,
)
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

CSRF_SECRET = "brand-pages-test-csrf-not-a-deployment-secret"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakeTenant:
    id = TENANT_ID
    slug = "alpha"
    name = "Alpha"


class FakeParty:
    id = uuid.UUID("99999999-9999-9999-9999-999999999999")


class FakeStore:
    """Fits BrandFiles. Refuses anything that is not PNG, JPEG or WebP by content."""

    def __init__(self) -> None:
        self.saved: list[tuple[str, bytes]] = []

    def save(self, db, *, scope, filename, media_type, chunks, max_bytes=None):
        content = b"".join(chunks)
        if not content.startswith((b"\x89PNG", b"\xff\xd8\xff", b"RIFF")):
            raise ValueError("not a picture")
        ref = uuid.uuid4()
        self.saved.append((str(ref), content))
        return ref

    def read_target(self, db, *, scope, file_ref):
        raise NotImplementedError

    def read_checked(self, *, scope, target):
        raise NotImplementedError


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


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


def build(
    db,
    monkeypatch,
    *,
    allowed=(
        "brand_profiles.read",
        "brand_profiles.manage",
        "brand_profiles.publish",
    ),
    store=None,
    csrf=True,
):
    asked: list[str] = []

    def stub(code: str):
        def dependency():
            asked.append(code)
            if code not in allowed:
                raise ForbiddenError("no")
            return FakeParty()

        return dependency

    monkeypatch.setattr(web_deps, "require_web_permission", stub)
    from dotmac_brand_profiles import manifest as manifest_module
    from dotmac_brand_profiles import versions as versions_module
    from dotmac_brand_profiles import web as web_module

    importlib.reload(web_module)
    may = lambda db, *, tenant, party, code: code in allowed  # noqa: E731
    monkeypatch.setattr(web_module, "authorize_party", may)
    monkeypatch.setattr(record_versions, "authorize_party", may)
    monkeypatch.setattr(record_versions, "require_web_permission", stub)
    importlib.reload(versions_module)
    importlib.reload(web_module)
    monkeypatch.setattr(web_module, "authorize_party", may)
    importlib.reload(manifest_module)
    module = manifest_module.module
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    app = FastAPI()
    # What composition installs for `status_of` (create_app and attach_modules).
    app.state.status_vocabulary_registry = StatusVocabularyRegistry.from_manifests(
        [module]
    )
    register_error_handlers(app)
    if csrf:
        app.add_middleware(CSRFMiddleware, enabled=True, secret=CSRF_SECRET)
    manifests = (module,)
    registry = WebSurfaceRegistry(
        manifests=manifests,
        facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("layouts/admin.html"),
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        authentication_profiles=(),
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        ui_contract_version=1,
    )
    import dotmac_ui

    compose_templates(
        packaged_dirs=[Path(dotmac_ui.template_dir())],
    )
    mount_web_surfaces(app, registry=registry, enabled_modules=frozenset({module.code}))

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        request.state.tenant = FakeTenant()
        return await call_next(request)

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_tenant] = lambda: FakeTenant()
    if store is not None:
        app.state.brand_files = BrandAssetBinding(
            store, scope_for=lambda t: t, release=lambda db: None
        )
    return TestClient(app, raise_server_exceptions=False), asked


@pytest.fixture
def client(db, monkeypatch):
    return build(db, monkeypatch)[0]


BASE = f"/admin/settings/brand/of/{TENANT_ID}"
PAGE = "/admin/settings/brand/branding"


def token(client) -> str:
    page = client.get(PAGE)
    assert page.status_code == 200, page.text[:400]
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def draft(client, *, files=None, csrf=None, **data):
    data.setdefault("display_name", "Acme")
    return client.post(
        f"{BASE}/versions",
        data={"csrf_token": csrf or token(client), **data},
        files=files,
    )


def confirmed(client, number: int, action: str = "publish", **data):
    page = client.get(f"{BASE}/versions/{number}/confirm").text
    seen = re.search(r'name="seen" value="([0-9a-f]+)"', page)
    return client.post(
        f"{BASE}/versions/{number}/{action}",
        data={
            "csrf_token": token(client),
            "confirm": "yes",
            "seen": seen.group(1) if seen else "",
            **data,
        },
    )


def publish(client, db, *, files=None, **data) -> None:
    got = draft(client, files=files, **data)
    assert "as a draft" in got.text, got.text[-2000:]
    done = confirmed(client, state(db).version + 1)
    assert "is now published" in done.text, done.text[-2000:]


def state(db):
    from dotmac_brand_profiles import pages

    return pages.current_state(db, TENANT_ID)


def test_the_settings_pages_draw_with_the_declared_words(client) -> None:
    for path in (PAGE, "/admin/settings/brand/organisation"):
        page = client.get(path).text
        for word in ("Company name", "Legal name", "Legal address", "Save version"):
            assert word in page, (path, word)


def test_a_tenants_rename_of_a_word_shows_on_the_page(db, monkeypatch) -> None:
    client, _ = build(db, monkeypatch)
    monkeypatch.setattr(
        "dotmac_kernel.wording.load_words",
        lambda db, reg, tenant, owner: {"brand_profiles.display_name": "Trading name"},
    )
    client.app.state.wording_registry = type("R", (), {})()
    assert "Trading name" in client.get(PAGE).text


def test_a_draft_alone_changes_nothing_and_publishing_names_the_person(
    client, db
) -> None:
    draft(client, tagline="We connect", primary_hex="#1f4e8c", reason="launch")
    assert state(db).profile_id is None
    assert "is now published" in confirmed(client, 1).text
    from dotmac_brand_profiles import list_versions

    now = state(db)
    assert (now.version, now.status, now.values["tagline"]) == (
        1,
        "active",
        "We connect",
    )
    (row,) = list_versions(db, tenant_id=TENANT_ID, profile_id=now.profile_id)
    assert (row.saved_by, row.reason) == (str(FakeParty.id), "launch")


def test_who_may_draft_may_not_publish_and_a_reader_may_do_neither(
    db, monkeypatch
) -> None:
    client, _ = build(
        db, monkeypatch, allowed=("brand_profiles.read", "brand_profiles.manage")
    )
    csrf = token(client)
    draft(client, csrf=csrf)
    for action in ("publish", "restore"):
        got = client.post(
            f"{BASE}/versions/1/{action}",
            data={"csrf_token": csrf, "confirm": "yes", "seen": "x"},
        )
        assert got.status_code == 403
    assert client.get(f"{BASE}/versions/1/confirm").status_code == 403
    assert state(db).profile_id is None

    reader, _ = build(db, monkeypatch, allowed=("brand_profiles.read",))
    page = reader.get(PAGE).text
    assert "Save version" not in page and "Discard draft" not in page
    got = reader.post(f"{BASE}/versions", data={"csrf_token": csrf})
    assert got.status_code == 403


def test_without_the_read_permission_no_page_opens(db, monkeypatch) -> None:
    client, _ = build(db, monkeypatch, allowed=())
    for path in (PAGE, "/admin/settings/brand/organisation", BASE):
        assert client.get(path).status_code == 403


def test_a_post_without_the_csrf_token_is_refused(client, db) -> None:
    for path in (f"{BASE}/versions", f"{BASE}/discard", f"{BASE}/versions/1/publish"):
        assert client.post(path, data={"display_name": "X"}).status_code == 403
    assert state(db).profile_id is None


def test_another_organisations_id_is_not_found(client) -> None:
    assert client.get(f"/admin/settings/brand/of/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"display_name": ""}, "A name is required."),
        ({"primary_hex": "red;}body{x:y"}, "Use a colour such as"),
        ({"primary_hex": "#abc"}, "Use a colour such as"),
        ({"legal_name": "Acme Ltd"}, "needs an address"),
        ({"legal_address": "1 Road"}, "needs an address"),
        ({"support_email": "not-an-email"}, "valid e-mail"),
        ({"support_phone": "call us"}, "Use digits"),
        ({"support_url": "javascript:alert(1)"}, "web address starting with https"),
        ({"support_url": "//example.test"}, "web address starting with https"),
        ({"tagline": "one\r\ntwo"}, "without line breaks"),
        ({"sender_name": "a\nb"}, "without line breaks"),
        ({"display_name": "x" * 161}, "Use at most 160"),
        ({"reason": "x" * 501}, "Use at most 500"),
    ],
)
def test_a_bad_value_is_refused_kept_and_nothing_is_saved(
    client, db, data, said
) -> None:
    got = draft(client, **data)
    assert got.status_code == 200 and said in got.text, got.text[-2000:]
    from dotmac_brand_profiles import versions

    assert versions.draft_of(db, TENANT_ID) is None and state(db).profile_id is None


def test_a_legal_name_once_in_force_is_never_blanked(client, db) -> None:
    publish(client, db, legal_name="Acme Ltd", legal_address="1 Road")
    got = draft(client, legal_name="", legal_address="")
    assert "needs an address" in got.text


def test_the_preview_while_typing_saves_nothing(client, db) -> None:
    got = client.post(
        f"{BASE}/draft-preview",
        data={
            "csrf_token": token(client),
            "display_name": "Preview Co",
            "primary_hex": "#777777",
        },
    )
    assert "Preview Co" in got.text and "hard to read" in got.text
    from dotmac_brand_profiles import versions

    assert versions.draft_of(db, TENANT_ID) is None and state(db).profile_id is None


def test_a_draft_made_before_another_publish_is_refused(client, db) -> None:
    publish(client, db, display_name="One")
    draft(client, display_name="Mine")
    from dotmac_brand_profiles import (
        ProfileFields,
        UpsertTenantProfileCommand,
        pages,
        upsert_tenant_profile,
    )

    upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id="else",
            tenant_id=TENANT_ID,
            scope_type="tenant",
            profile_code=pages.PRIMARY_PROFILE_CODE,
            fields=ProfileFields(display_name="Two"),
            saved_by="x",
            expected_version=1,
        ),
    )
    db.commit()
    assert "newer version (2)" in confirmed(client, 3).text
    assert state(db).values["display_name"] == "Two"


def test_publishing_keeps_the_locks_and_clears_what_was_emptied(client, db) -> None:
    publish(client, db, tagline="Old", primary_hex="#1f4e8c")
    from dotmac_brand_profiles import (
        ProfileFields,
        UpsertTenantProfileCommand,
        pages,
        upsert_tenant_profile,
    )

    upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id="lk",
            tenant_id=TENANT_ID,
            scope_type="tenant",
            profile_code=pages.PRIMARY_PROFILE_CODE,
            fields=ProfileFields(),
            saved_by="x",
            expected_version=1,
            lock=["support_phone"],
        ),
    )
    db.commit()
    publish(client, db, tagline="", primary_hex="")
    now = state(db)
    assert now.locks == ("support_phone",)
    assert now.values["tagline"] is None and now.values["primary_hex"] is None


def test_going_back_makes_a_new_version_and_keeps_the_legal_identity(
    client, db
) -> None:
    publish(client, db, display_name="First")
    publish(
        client, db, display_name="Second", legal_name="Acme Ltd", legal_address="1 Road"
    )
    assert "Restored version 1" in confirmed(client, 1, "restore").text
    now = state(db)
    assert (now.version, now.values["display_name"]) == (3, "First")
    assert now.values["legal_name"] == "Acme Ltd"
    assert "keeps the locks in force now" in client.get(PAGE).text


def test_a_published_version_cannot_be_edited(client, db) -> None:
    publish(client, db, display_name="First")
    got = client.post(
        f"{BASE}/versions/1/edit",
        data={"csrf_token": token(client), "display_name": "Changed"},
    )
    assert "not accepted" in got.text and state(db).values["display_name"] == "First"


def test_a_draft_can_be_thrown_away(client, db) -> None:
    draft(client)
    assert "Discard draft" in client.get(PAGE).text
    client.post(f"{BASE}/discard", data={"csrf_token": token(client)})
    from dotmac_brand_profiles import versions

    assert versions.draft_of(db, TENANT_ID) is None


def test_the_history_shows_the_persons_name_never_their_id(client, db) -> None:
    publish(client, db, reason="one")
    page = client.get(PAGE).text
    assert str(FakeParty.id) not in page
    from dotmac_kernel.models import Party

    db.add(
        Party(
            id=FakeParty.id,
            tenant_id=TENANT_ID,
            party_type="person",
            display_name="Ada Lovelace",
        )
    )
    db.commit()
    page = client.get(PAGE).text
    assert "Ada Lovelace" in page and str(FakeParty.id) not in page


# ── pictures ────────────────────────────────────────────────────────────────


def logo(content: bytes = PNG, name: str = "logo.png"):
    return {"logo_file_ref": (name, content, "image/png")}


def test_pictures_are_not_offered_or_accepted_without_a_file_store(client, db) -> None:
    assert 'type="file"' not in client.get(PAGE).text
    assert "cannot be saved here yet" in draft(client, files=logo()).text
    assert state(db).profile_id is None


def test_a_picture_is_stored_with_the_draft_and_published(db, monkeypatch) -> None:
    store = FakeStore()
    client, _ = build(db, monkeypatch, store=store)
    assert 'type="file"' in client.get(PAGE).text
    publish(client, db, files=logo())
    assert state(db).values["logo_file_ref"] == store.saved[0][0]
    # a later draft without an upload keeps it, and no page carries the number
    publish(client, db, display_name="Acme 2")
    assert state(db).values["logo_file_ref"] == store.saved[0][0]
    assert store.saved[0][0] not in client.get(f"{BASE}/versions/2").text
    publish(client, db, logo_file_ref__remove="1")
    assert state(db).values["logo_file_ref"] is None


def test_a_posted_file_number_is_never_taken(db, monkeypatch) -> None:
    client, _ = build(db, monkeypatch, store=FakeStore())
    publish(client, db, logo_file_ref=str(uuid.uuid4()))
    assert state(db).values["logo_file_ref"] is None


@pytest.mark.parametrize(
    ("content", "said"),
    [
        (b"<svg onload=alert(1)>", "PNG, JPEG or WebP"),
        (b"\x89PNG" + b"0" * (2 * 1024 * 1024 + 10), "larger than"),
    ],
)
def test_a_bad_picture_is_refused_and_nothing_is_kept(
    db, monkeypatch, content, said
) -> None:
    store = FakeStore()
    client, _ = build(db, monkeypatch, store=store)
    assert said in draft(client, files=logo(content)).text
    assert store.saved == [] and state(db).profile_id is None


def test_the_rights_are_the_administrators_by_default() -> None:
    from dotmac_brand_profiles.manifest import module

    held = {p.code: tuple(p.default_roles) for p in module.permissions}
    assert set(held) == {
        "brand_profiles.read",
        "brand_profiles.manage",
        "brand_profiles.publish",
    }
    assert set(held.values()) == {("admin",)}


def test_every_page_handler_is_a_plain_def() -> None:
    """A handler that waits on the database must run in a worker thread."""
    import inspect

    from dotmac_brand_profiles import web

    for route in web.router.routes:
        endpoint = route.endpoint  # type: ignore[attr-defined]
        if endpoint.__module__.startswith("dotmac_brand_profiles"):
            assert not inspect.iscoroutinefunction(endpoint), route.path  # type: ignore[attr-defined]
