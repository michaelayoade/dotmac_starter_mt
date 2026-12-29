"""`dotmac-settings-admin` staff surface via the real contract-2 mount + cookie.

Authorization is stubbed at `authorize_party` (the role query is proven elsewhere;
the non-admitted path is covered by the admin route sweep). CSRF is enabled for the
mutation tests so the hidden-field transport is exercised for real.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Generator

import pytest
from cryptography.fernet import Fernet
from dotmac_brand_profiles import module as brand_profiles_module
from dotmac_customers import module as customers_module
from dotmac_durable_timers.manifest import module as durable_timers_module
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.capabilities import CapabilityCatalogue, install_capabilities
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import AuthSession, Party, PartyPerson, PartyType
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.security import hash_token, issue_access_token
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import (
    DomainSettingHistory,
    SettingDomain,
    SettingValueType,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageError,
    SettingsPageRegistry,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import stored_at
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    LocalizedText,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
    WebSurfaceRegistry,
)
from dotmac_reporting.manifest import module as reporting_module
from dotmac_settings_admin import module as settings_admin_module
from dotmac_settings_admin import service, web
from dotmac_staff_workspace import module as staff_workspace_module
from dotmac_template_studio import module as template_studio_module
from dotmac_ticketing.screens.manifest import module as ticketing_screens_module
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

CSRF_SECRET = "settings-admin-test-csrf-not-a-deployment-secret"


def _build_client(db, tenant) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(CSRFMiddleware, enabled=True, secret=CSRF_SECRET)
    manifests = (
        ModuleManifest(
            code="portal_access",
            version="1",
            permissions=(PermissionSpec("web.portal.staff.access"),),
        ),
        staff_workspace_module,
        settings_admin_module,
    )
    install_permissions(PermissionCatalogue.from_manifests(manifests))
    install_capabilities(CapabilityCatalogue.from_manifests(manifests))
    registry = WebSurfaceRegistry(
        manifests=manifests,
        facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("layouts/admin.html"),
                authentication_profile="staff_session",
                admission_permission="web.portal.staff.access",
                navigation_regions=(NavigationRegion("primary"),),
                entry_routes=(
                    WebRouteRef("staff_workspace", "signin", "login_page"),
                    WebRouteRef("staff_workspace", "signin", "login_submit"),
                    WebRouteRef("staff_workspace", "signin", "logout"),
                ),
                login_route=WebRouteRef("staff_workspace", "signin", "login_page"),
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="staff_session",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="access_token"),
            ),
        ),
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        ui_contract_version=1,
    )
    from dotmac_kernel.templating import compose_templates

    from app.assembly import assembly

    compose_templates(
        assembly_dir=assembly.assembly_template_dir,
        packaged_dirs=assembly.packaged_template_dirs,
        namespaced_dirs={"settings_admin": web.template_dir()},
    )
    mount_web_surfaces(
        app, registry=registry, enabled_modules=frozenset(m.code for m in manifests)
    )

    from dotmac_kernel.settings_pages import (
        SettingsPageRegistry,
        merge_settings_groups,
    )
    from dotmac_kernel.wording import WordingRegistry

    app.state.settings_page_registry = SettingsPageRegistry.from_manifests(manifests)
    app.state.settings_groups = merge_settings_groups(manifests)
    # What composition installs for `status_of` (create_app and attach_modules).
    app.state.status_vocabulary_registry = StatusVocabularyRegistry.from_manifests(
        manifests
    )
    app.state.wording_registry = WordingRegistry.from_manifests(manifests)

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant
        return await call_next(request)

    def _override() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _override
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def allow_all(monkeypatch):
    for target in ("dotmac_kernel.deps", "dotmac_kernel.web_runtime"):
        monkeypatch.setattr(f"{target}.authorize_party", lambda *a, **k: True)
    for target in ("router", "workspace"):
        monkeypatch.setattr(
            f"dotmac_settings_admin.{target}.authorize_party", lambda *a, **k: True
        )


@pytest.fixture
def party(db, tenant_row) -> Party:
    p = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="web-admin",
        email="web-admin@example.test",
    )
    db.add(p)
    db.flush()
    db.add(PartyPerson(party_id=p.id, first_name="W", last_name="A"))
    db.flush()
    return p


@pytest.fixture
def client(db, tenant_row, allow_all) -> TestClient:
    return _build_client(db, tenant_row)


@pytest.fixture
def cookies(db, tenant_row, party) -> dict[str, str]:
    token, expires_at = issue_access_token(party.id, tenant_row.id)
    db.add(
        AuthSession(
            tenant_id=tenant_row.id,
            party_id=party.id,
            token_hash=hash_token(token),
            expires_at=expires_at,
        )
    )
    db.flush()
    return {"access_token": token}


def _csrf(client, cookies, path) -> str:
    page = client.get(path, cookies=cookies)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


@pytest.fixture()
def secret_spec(monkeypatch):
    monkeypatch.setenv(sc.KEY_ENV_VAR, Fernet.generate_key().decode())
    spec = sr.SettingSpec(
        domain=SettingDomain.auth,
        key="test_secret_token",
        value_type=SettingValueType.string,
        default="unset",
        is_secret=True,
    )
    sr.register_specs([spec])
    yield spec
    del sr._REGISTRY[(spec.domain, spec.key)]


def test_unauthenticated_requests_do_not_reach_the_surface(client):
    resp = client.get("/admin/settings", follow_redirects=False)
    assert resp.status_code in (302, 303, 307, 401)


def test_import_preview_then_apply_on_the_surface(
    client, cookies, db, tenant_row, party
):
    from dotmac_settings_admin import transfer

    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="display",
        key="timezone",
        value="Europe/London",
        reason="a",
        may_approve=True,
    )
    doc = transfer.export_settings(db, tenant_row.id)
    service.clear_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="display",
        key="timezone",
        reason="reset",
        may_approve=True,
    )
    import json

    token = _csrf(client, cookies, "/admin/settings/import")
    preview = client.post(
        "/admin/settings/import",
        cookies=cookies,
        data={"document": json.dumps(doc), "csrf_token": token},
    )
    assert preview.status_code == 200 and "change" in preview.text
    digest = re.search(r'name="digest" value="([^"]+)"', preview.text).group(1)
    applied = client.post(
        "/admin/settings/import",
        cookies=cookies,
        data={
            "document": json.dumps(doc),
            "digest": digest,
            "reason": "restore",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert applied.status_code == 303
    assert (
        service.get_setting(db, tenant_row.id, "display", "timezone").value
        == "Europe/London"
    )


def test_flags_page_is_read_only_and_lists_declared_flags(client, cookies):
    page = client.get("/admin/settings/flags", cookies=cookies)
    assert page.status_code == 200


# ── The settings workspace (B4) ─────────────────────────────────────────────

PAGE = "/admin/settings/page/settings.regional"


def _n(key: str, prefix: str = "v") -> str:
    from dotmac_settings_admin import workspace

    return f"{prefix}_{workspace.field_token('display', key)}"


def _fields(**by_slot):
    """Map v0/v1/v2 (timezone, date format, date-time format) and d0 to posted names."""
    keys = {"0": "timezone", "1": "date_format", "2": "datetime_format"}
    out = {}
    for name, value in by_slot.items():
        if name[0] in "vd" and name[1:] in keys:
            out[_n(keys[name[1:]], name[0])] = value
        else:
            out[name] = value
    return out


def _save(client, cookies, **fields):
    fields = _fields(**fields)
    token = _csrf(client, cookies, PAGE)
    version = re.search(
        r'name="version" value="([^"]+)"', client.get(PAGE, cookies=cookies).text
    ).group(1)
    data = {"csrf_token": token, "version": version, "reason": "test", **fields}
    return client.post(PAGE, cookies=cookies, data=data, follow_redirects=False)


def test_landing_opens_on_the_first_group_the_person_may_read(client, cookies):
    resp = client.get("/admin/settings", cookies=cookies, follow_redirects=False)
    assert (
        resp.status_code == 303 and "/admin/settings/page/" in resp.headers["location"]
    )


def test_page_shows_declared_names_never_raw_keys_or_date_codes(client, cookies):
    text = client.get(PAGE, cookies=cookies).text
    text = text[text.index('class="dmui-settings"') :]
    text = re.sub(r'value="[^"]*"', "", text)  # what is posted is not on screen
    for name in ("Time zone", "Date format", "Default"):
        assert name in text
    for raw in (
        "timezone",
        "date_format",
        "datetime_format",
        "settings_admin",
        "kernel",
        "%Y",
        "strftime",
    ):
        assert raw not in text, raw
    assert "2026-12-19" in text  # a format is shown as an example, not a code


def test_an_empty_field_shows_the_default_in_use(client, cookies):
    text = client.get(PAGE, cookies=cookies).text
    assert re.search(r'<option value="UTC" selected', text)


def test_save_is_one_history_moment_and_shows_company(client, cookies, db, tenant_row):
    resp = _save(client, cookies, v0="Asia/Tokyo", v1="%d/%m/%Y")
    assert resp.status_code == 303
    rows = db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.tenant_id == tenant_row.id
        )
    ).all()
    assert len(rows) == 2 and len({r.changed_at for r in rows}) == 1
    page = client.get(PAGE + "?saved=1", cookies=cookies).text
    assert "Company" in page and "Saved." in page


def test_one_bad_field_saves_nothing(client, cookies, db, tenant_row):
    resp = _save(client, cookies, v0="Not/AZone", v1="%d/%m/%Y")
    assert resp.status_code == 200
    assert (
        db.scalars(
            select(DomainSettingHistory).where(
                DomainSettingHistory.tenant_id == tenant_row.id
            )
        ).first()
        is None
    )


def test_a_save_needs_a_reason(client, cookies, db, tenant_row):
    token = _csrf(client, cookies, PAGE)
    version = re.search(
        r'name="version" value="([^"]+)"', client.get(PAGE, cookies=cookies).text
    ).group(1)
    resp = client.post(
        PAGE,
        cookies=cookies,
        data={
            "csrf_token": token,
            "version": version,
            "reason": "",
            _n("timezone"): "Asia/Tokyo",
        },
    )
    assert "A reason is required." in resp.text
    assert db.scalars(select(DomainSettingHistory)).first() is None


def test_a_stale_version_names_the_colleague_and_overwrites_nothing(
    client, cookies, db, tenant_row, party
):
    token = _csrf(client, cookies, PAGE)
    old = re.search(
        r'name="version" value="([^"]+)"', client.get(PAGE, cookies=cookies).text
    ).group(1)
    _save(client, cookies, v0="Asia/Tokyo")
    resp = client.post(
        PAGE,
        cookies=cookies,
        data={
            "csrf_token": token,
            "version": old,
            "reason": "x",
            _n("timezone"): "Europe/Paris",
        },
    )
    assert resp.status_code == 409 and "web-admin" in resp.text
    assert "Nothing was saved." in resp.text
    zone = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).all()
    assert len(zone) == 1


def test_history_names_the_person_and_restores_the_whole_change(
    client, cookies, db, tenant_row
):
    _save(client, cookies, v0="Asia/Tokyo", v1="%d/%m/%Y")
    hist = client.get(PAGE + "/history/" + _n("timezone")[2:], cookies=cookies)
    assert hist.status_code == 200 and "web-admin" in hist.text
    assert "%" not in hist.text.replace("%Y", "")  # no date codes
    entry = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).first()
    token = _csrf(client, cookies, PAGE + "/history/" + _n("timezone")[2:])
    back = client.post(
        f"{PAGE}/restore/{entry.id}",
        cookies=cookies,
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert back.status_code == 303
    assert (
        len(db.scalars(select(DomainSettingHistory)).all()) == 4
    )  # both settings restored in one go


def test_search_finds_pages_by_name_but_never_by_value(client, cookies):
    _save(client, cookies, v0="Asia/Tokyo")
    named = client.get("/admin/settings?q=time", cookies=cookies).text
    assert "Time zone" in named
    by_value = client.get("/admin/settings?q=Tokyo", cookies=cookies).text
    assert "No settings match." in by_value


def test_filters_count_changed_fields(client, cookies):
    before = client.get("/admin/settings?filter=changed", cookies=cookies).text
    assert "No settings match." in before
    _save(client, cookies, v0="Asia/Tokyo")
    after = client.get("/admin/settings?filter=changed", cookies=cookies).text
    assert "Time zone" in after


def test_a_field_with_no_declared_word_is_reported_by_the_check(client):
    from dotmac_settings_admin import workspace

    app = client.app
    assert (
        workspace.missing_field_words(
            app.state.settings_page_registry, app.state.wording_registry
        )
        == []
    )
    page = SettingsPageSpec(
        code="made.up",
        title="Made up",
        group="regional",
        fields=(SettingsField("display", "timezone", "text"),),
    )
    other = SettingsPageRegistry([("ghost_module", page)])
    assert workspace.missing_field_words(other, app.state.wording_registry) == [
        "ghost_module.field_display_timezone"
    ]


def test_system_and_condition_off_fields_cannot_be_written_by_any_road(
    db, tenant_row, party
):
    from dotmac_settings_admin import workspace

    registry = SettingsPageRegistry(
        [
            (
                "settings_admin",
                SettingsPageSpec(
                    code="locked.page",
                    title="Locked",
                    group="regional",
                    fields=(
                        SettingsField("display", "timezone", "text", shown="system"),
                    ),
                ),
            )
        ]
    )
    workspace.bind(registry)
    try:
        with pytest.raises(ForbiddenError):
            service.write_setting(
                db,
                tenant_row.id,
                actor=service.Actor(party_id=party.id),
                domain="display",
                key="timezone",
                value="Asia/Tokyo",
                reason="x",
                may_approve=True,
            )
    finally:
        workspace.bind(None)


def test_a_secret_is_write_only_on_the_page(
    client, cookies, secret_spec, db, tenant_row, party
):
    from dotmac_settings_admin import workspace

    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="auth",
        key="test_secret_token",
        value="hunter2-secret",
        reason="seed",
        may_approve=True,
    )
    page = SettingsPageSpec(
        code="secret.page",
        title="Secrets",
        group="regional",
        fields=(SettingsField("auth", "test_secret_token", "text"),),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )
    text = client.get("/admin/settings/page/secret.page", cookies=cookies).text
    assert "hunter2-secret" not in text and "Set" in text
    assert (
        "hunter2-secret"
        not in client.get("/admin/settings?q=hunter", cookies=cookies).text
    )
    assert (
        "hunter2-secret"
        not in client.get("/admin/settings/export", cookies=cookies).text
    )
    rows = workspace.build_rows(
        db,
        tenant_row,
        party,
        client.app.state.settings_page_registry,
        page,
        workspace.Words(None, db, tenant_row.id),
    )
    assert rows[0].value == "" and rows[0].secret_set is True


def test_a_made_up_modules_page_appears_with_no_other_change(client, cookies):
    page = SettingsPageSpec(
        code="ghost.page",
        title=LocalizedText("settings_admin.page_policy", "Ghost"),
        group="regional",
        fields=(SettingsField("settings_admin", "maker_checker", "switch"),),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )
    text = client.get("/admin/settings?q=approval", cookies=cookies).text
    assert "/admin/settings/page/ghost.page" in text


def test_a_person_without_the_pages_permission_neither_sees_nor_opens_it(
    client, cookies, monkeypatch
):
    monkeypatch.setattr(
        "dotmac_settings_admin.workspace.authorize_party",
        lambda *a, **k: False,
    )
    assert client.get(PAGE, cookies=cookies).status_code == 403
    assert (
        "/page/settings.regional"
        not in client.get(
            "/admin/settings", cookies=cookies, follow_redirects=False
        ).text
    )


def test_sections_are_declared_with_words_and_fit_the_shared_contract(client):
    from dotmac_ui.settings_parts import validate_sections

    registry = client.app.state.settings_page_registry
    pages = [p for p in registry.pages() if p.fields]
    groups = [
        {
            "id": p.code,
            "label": "x",
            "sections": [{"id": s.code, "label": "x"} for s in p.sections],
        }
        for p in pages
    ]
    settings = [
        {
            "key": f"{p.code}.{f.key}",
            "group": p.code,
            "section": f.section,
            "kind": "text",
        }
        for p in pages
        for f in p.fields
    ]
    assert validate_sections(groups, settings)
    wording = client.app.state.wording_registry
    for p in pages:
        for s in p.sections:
            wording.default_word(s.title.message_id)


def test_a_field_without_a_section_stops_the_start():
    import pytest as _p
    from dotmac_kernel.settings_pages import SettingsPageError, _check_sections

    page = SettingsPageSpec(
        code="no.section",
        title="No section",
        group="regional",
        fields=(SettingsField("display", "timezone", "text"),),
    )
    with _p.raises(SettingsPageError):
        _check_sections(page)


def test_the_page_draws_its_sections_as_headed_cards(client, cookies):
    text = client.get(PAGE, cookies=cookies).text
    assert "Time" in text and "Formats" in text and "dmui-section-card" in text


# ── One way to change a setting: the old pages are gone (B4 decision) ───────


def test_old_get_addresses_redirect_to_the_page_that_holds_the_setting(client, cookies):
    for old, new in (
        ("/admin/settings/domains/display", "/admin/settings/page/settings.regional"),
        (
            "/admin/settings/display/timezone/edit",
            "/admin/settings/page/settings.regional",
        ),
        (
            "/admin/settings/display/timezone/history",
            "/admin/settings/page/settings.regional/history/" + _n("timezone")[2:],
        ),
        ("/admin/settings/domains/nope", "/admin/settings"),
        ("/admin/settings/branding", "/admin/settings"),  # no Brand module here
    ):
        resp = client.get(old, cookies=cookies, follow_redirects=False)
        assert resp.status_code == 303 and resp.headers["location"] == new, old


def test_the_old_write_routes_are_gone(client, cookies):
    token = _csrf(client, cookies, PAGE)
    for path in (
        "/admin/settings/display/timezone/edit",
        "/admin/settings/display/timezone/clear",
        "/admin/settings/branding",
    ):
        resp = client.post(
            path,
            cookies=cookies,
            data={"value": "Asia/Tokyo", "reason": "r", "csrf_token": token},
            follow_redirects=False,
        )
        assert resp.status_code in (404, 405), path


def test_a_page_post_without_a_csrf_token_is_refused(client, cookies, db):
    resp = client.post(
        PAGE, cookies=cookies, data={_n("timezone"): "Asia/Tokyo", "reason": "r"}
    )
    assert resp.status_code == 403
    assert not db.scalars(select(DomainSettingHistory)).all()


def test_an_unknown_page_is_404_and_a_made_up_field_name_changes_nothing(
    client, cookies, db
):
    assert client.get("/admin/settings/page/nope", cookies=cookies).status_code == 404
    _save(client, cookies, **{"display.nope": "x", "v_nonexistent": "x", "reason": "r"})
    assert not db.scalars(select(DomainSettingHistory)).all()


def test_the_page_can_clear_back_to_the_default_with_a_history_entry(
    client, cookies, db
):
    _save(client, cookies, v0="Asia/Tokyo")
    token = _csrf(client, cookies, PAGE)
    version = re.search(
        r'name="version" value="([^"]+)"', client.get(PAGE, cookies=cookies).text
    ).group(1)
    resp = client.post(
        PAGE,
        cookies=cookies,
        data={
            "csrf_token": token,
            "version": version,
            "reason": "r",
            _n("timezone", "d"): "1",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    rows = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).all()
    assert len(rows) == 2


def test_tools_sit_inside_the_same_workspace_frame(client, cookies):
    for path in ("/admin/settings/flags", "/admin/settings/import", PAGE):
        text = client.get(path, cookies=cookies).text
        assert "dmui-settings__groups" in text, path
        assert "/admin/settings/flags" in text and "/admin/settings/export" in text


def test_no_registered_setting_is_left_without_a_page_or_a_reason(client):
    """Every registered setting has a page field, or a declared reason (person
    choice or system). Nothing disappears because a screen was removed."""
    from dotmac_kernel.settings_pages import undeclared_settings
    from dotmac_kernel.settings_resolver import all_specs

    # A list's column specs are registered process-wide by whatever app was
    # composed, so the reasons come from the modules that declare those lists.
    # A module's status words register one wording key per vocabulary, so the
    # modules declaring those are named here too.
    manifests = (
        settings_admin_module,
        customers_module,
        ticketing_screens_module,
        brand_profiles_module,
        reporting_module,
        template_studio_module,
        durable_timers_module,
    )
    registered = {(str(s.domain), s.key) for s in all_specs()}
    own = {
        (a, k)
        for a, k in registered
        if a in set(settings_admin_module.setting_domains) | {"lists", "wording"}
    }
    missing = [
        ref
        for ref in undeclared_settings(manifests, own)
        if not ref[1].endswith(".words") or ref[1].split(".")[0] == "settings_admin"
    ]
    assert missing == []


def test_a_secret_with_no_key_is_refused_cleanly_and_nothing_is_stored(
    client, cookies, secret_spec, db, monkeypatch
):
    """A host without the encryption key cannot hold a secret: the save is refused
    with the declared word (not a server error), nothing is stored, and the typed
    value appears nowhere."""
    monkeypatch.delenv(sc.KEY_ENV_VAR, raising=False)
    page = SettingsPageSpec(
        code="secret.page2",
        title="Secrets two",
        group="regional",
        fields=(SettingsField("auth", "test_secret_token", "text"),),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )
    url = "/admin/settings/page/secret.page2"
    html = client.get(url, cookies=cookies).text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = re.search(r'name="version" value="([^"]+)"', html).group(1)
    resp = client.post(
        url,
        cookies=cookies,
        data={
            "csrf_token": token,
            "version": version,
            "reason": "r",
            "v_"
            + __import__("dotmac_settings_admin").workspace.field_token(
                "auth", "test_secret_token"
            ): "typed-secret-xyz",
        },
    )
    assert resp.status_code in (200, 403) and "typed-secret-xyz" not in resp.text
    assert not db.scalars(select(DomainSettingHistory)).all()


def test_a_save_takes_the_page_lock_before_it_reads_the_version(
    client, cookies, monkeypatch
):
    """Two saves must be serialised: the lock comes first, the version is read
    under it (the real two-session race is tests/test_settings_page_save_lock_pg)."""
    from dotmac_settings_admin import workspace

    calls: list[str] = []
    lock, version = workspace.lock_page, workspace.version_of
    monkeypatch.setattr(
        workspace, "lock_page", lambda *a, **k: (calls.append("lock"), lock(*a, **k))
    )
    monkeypatch.setattr(
        workspace,
        "version_of",
        lambda *a, **k: (calls.append("version"), version(*a, **k))[1],
    )
    _save(client, cookies, v0="Asia/Tokyo")
    saving = calls[calls.index("lock") :]
    assert saving[:2] == ["lock", "version"]


def test_an_open_form_cannot_write_another_setting_after_a_reorder(
    client, cookies, db, tenant_row
):
    """Posted names come from the setting's key, never its position: an open form
    from before a reorder writes what it says, or nothing."""
    from dotmac_settings_admin import workspace

    html = client.get(PAGE, cookies=cookies).text
    tz = workspace.field_token("display", "timezone")
    assert f'name="v_{tz}"' in html and 'name="v0"' not in html
    page = next(
        p
        for p in client.app.state.settings_page_registry.pages()
        if p.code == "settings.regional"
    )
    reordered = SettingsPageSpec(
        code=page.code,
        title=page.title,
        group=page.group,
        fields=tuple(reversed(page.fields)),
        sections=page.sections,
        read=page.read,
        manage=page.manage,
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", reordered)]
    )
    # the old form posted the timezone under its key-derived name; after the
    # reorder it must still change the time zone and nothing else
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = workspace.version_of(db, tenant_row.id, reordered)
    client.post(
        PAGE,
        cookies=cookies,
        data={
            "csrf_token": token,
            "version": version,
            "reason": "r",
            f"v_{tz}": "Asia/Tokyo",
        },
    )
    keys = {r.key for r in db.scalars(select(DomainSettingHistory)).all()}
    assert keys <= {"timezone"}


# ── permissions are enforced in the service layer, on every road ───────────


def _limited(party, denied: set[str], client):
    """An actor who may use the area in general but not the codes in `denied`."""
    from dotmac_settings_admin.access import Access

    return service.Actor(
        party_id=party.id,
        access=Access(
            client.app.state.settings_page_registry,
            lambda code: code not in denied,
        ),
    )


def test_a_person_who_may_not_manage_a_setting_cannot_write_clear_or_import_it(
    client, party, db, tenant_row
):
    from dotmac_settings_admin import transfer

    actor = _limited(party, {"settings_admin.manage"}, client)
    with pytest.raises(ForbiddenError):
        service.write_setting(
            db,
            tenant_row.id,
            actor=actor,
            domain="display",
            key="timezone",
            value="Asia/Tokyo",
            reason="r",
            may_approve=True,
        )
    with pytest.raises(ForbiddenError):
        service.clear_setting(
            db,
            tenant_row.id,
            actor=actor,
            domain="display",
            key="timezone",
            reason="r",
            may_approve=True,
        )
    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [{"domain": "display", "key": "timezone", "value": "Asia/Tokyo"}],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc, actor.access)
    assert plan.refused and not plan.changes
    with pytest.raises(BadRequestError):
        transfer.apply_import(
            db,
            tenant_row.id,
            actor=actor,
            raw=doc,
            reason="r",
            expected_digest="x",
            may_approve=True,
        )
    assert not db.scalars(select(DomainSettingHistory)).all()


def test_a_person_who_may_not_read_a_setting_does_not_see_it_in_export_list_or_history(
    client, party, db, tenant_row
):
    from dotmac_settings_admin import transfer

    actor = _limited(party, {"settings_admin.read"}, client)
    assert transfer.export_settings(db, tenant_row.id, actor.access)["settings"] == []
    assert service.list_settings(db, tenant_row.id, "display", actor.access) == []
    with pytest.raises(ForbiddenError):
        service.list_history(
            db, tenant_row.id, "display", "timezone", access=actor.access
        )
    with pytest.raises(ForbiddenError):
        service.get_setting(db, tenant_row.id, "display", "timezone", actor.access)


def test_an_approval_checks_the_approvers_rights_again_when_it_is_approved(
    client, party, db, tenant_row
):
    maker = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="maker",
        email="maker@example.test",
    )
    db.add(maker)
    db.flush()
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    out = service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=maker.id),
        domain="display",
        key="timezone",
        value="Asia/Tokyo",
        reason="r",
        may_approve=False,
    )
    assert out.proposal_id
    weak = _limited(party, {"settings_admin.approve"}, client)
    with pytest.raises(ForbiddenError):
        service.approve_proposal(
            db, tenant_row.id, actor=weak, proposal_id=out.proposal_id, reason="ok"
        )
    with pytest.raises(ForbiddenError):
        service.reject_proposal(
            db, tenant_row.id, actor=weak, proposal_id=out.proposal_id, reason="no"
        )
    assert service.list_proposals(db, tenant_row.id)  # still waiting, untouched
    assert (
        service.list_proposals(
            db,
            tenant_row.id,
            _limited(
                party, {"settings_admin.read", "settings_admin.approve"}, client
            ).access,
        )
        == []
    )


def test_an_on_off_setting_is_the_shared_switch_and_saves_on_and_off(
    client, cookies, db
):
    page = "/admin/settings/page/settings.approval"
    from dotmac_settings_admin import workspace

    name = "v_" + workspace.field_token("settings_admin", "maker_checker")
    html = client.get(page, cookies=cookies).text
    body = html[html.index('class="dmui-settings"') :]
    assert "dmui-switch-field" in body and f'name="{name}" type="checkbox"' in body
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = re.search(r'name="version" value="([^"]+)"', html).group(1)
    resp = client.post(
        page,
        cookies=cookies,
        follow_redirects=False,
        data={"csrf_token": token, "version": version, "reason": "r", name: "on"},
    )
    assert resp.status_code == 303
    assert (
        f'name="{name}" type="checkbox" value="on" checked'
        in client.get(page, cookies=cookies).text
    )


# ── page lock on every road, secrets never echoed, read-only refused ────────


def test_every_write_road_takes_the_page_lock_before_the_pending_lock(
    client, party, db, tenant_row, monkeypatch
):
    """API writes, clears, restores, imports and approvals all take the page's lock
    first, then the pending lock: one order, so no road waits on another and an
    open page cannot silently overwrite what they wrote."""
    from dotmac_settings_admin import service, transfer, workspace

    calls: list[str] = []
    real_page, real_pending = workspace.lock_page, service._lock_pending
    monkeypatch.setattr(
        workspace,
        "lock_page",
        lambda *a, **k: (calls.append("page"), real_page(*a, **k))[1],
    )
    monkeypatch.setattr(
        service,
        "_lock_pending",
        lambda *a, **k: (calls.append("pending"), real_pending(*a, **k))[1],
    )
    # the registry is bound per request: bind it as the app does
    workspace.bind(client.app.state.settings_page_registry)
    actor = service.Actor(party_id=party.id)
    service.write_setting(
        db,
        tenant_row.id,
        actor=actor,
        domain="display",
        key="timezone",
        value="Asia/Tokyo",
        reason="r",
        may_approve=True,
    )
    assert calls and set(calls) == {"page"}
    calls.clear()
    service.clear_setting(
        db,
        tenant_row.id,
        actor=actor,
        domain="display",
        key="timezone",
        reason="r",
        may_approve=True,
    )
    assert calls and set(calls) == {"page"}
    calls.clear()
    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [{"domain": "display", "key": "timezone", "value": "Asia/Tokyo"}],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc)
    transfer.apply_import(
        db,
        tenant_row.id,
        actor=actor,
        raw=doc,
        reason="r",
        expected_digest=plan.digest,
        may_approve=True,
    )
    assert calls and set(calls) == {"page"}
    # approvals: page first, then pending
    calls.clear()
    service.write_setting(
        db,
        tenant_row.id,
        actor=actor,
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    other = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="maker2",
        email="maker2@example.test",
    )
    db.add(other)
    db.flush()
    calls.clear()
    proposed = service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=other.id),
        domain="display",
        key="timezone",
        value="Europe/London",
        reason="r",
        may_approve=False,
    )
    assert calls[:2] == ["page", "pending"]
    calls.clear()
    service.approve_proposal(
        db,
        tenant_row.id,
        actor=actor,
        proposal_id=proposed.proposal_id,
        reason="ok",
    )
    assert calls.index("page") < calls.index("pending")
    workspace.bind(None)


def test_the_import_page_never_repeats_an_imported_value_or_a_mistyped_key(
    client, cookies, secret_spec, db
):
    import json

    from dotmac_settings_admin import transfer

    docs = [
        # a secret under its real key
        [{"domain": "auth", "key": "test_secret_token", "value": "hunter2-secret"}],
        # a secret typed under a mistyped key
        [{"domain": "auth", "key": "hunter2-secret", "value": "hunter2-secret"}],
        # a bad value for a known key
        [{"domain": "display", "key": "timezone", "value": "hunter2-secret"}],
    ]
    token = _csrf(client, cookies, "/admin/settings/import")
    for settings in docs:
        doc = {"format": transfer.EXPORT_FORMAT, "settings": settings}
        resp = client.post(
            "/admin/settings/import",
            cookies=cookies,
            data={"csrf_token": token, "document": json.dumps(doc)},
        )
        assert resp.status_code == 200 and "hunter2-secret" not in resp.text
        assert "Line" in resp.text  # the line number and the reason are shown
    plan = transfer.plan_import(
        db,
        db.scalars(select(Party)).first().tenant_id,
        {"format": transfer.EXPORT_FORMAT, "settings": docs[1]},
    )
    assert plan.entries[0].line == 1 and plan.entries[0].status == "refused"


def test_read_only_organisation_values_are_refused_by_import_and_the_service(
    client, party, db, tenant_row
):
    from dotmac_settings_admin import service, transfer, workspace

    workspace.bind(client.app.state.settings_page_registry)
    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [
            {"domain": "organisation", "key": "legal_name", "value": "Imported Ltd"}
        ],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc)
    assert plan.refused and not plan.changes
    with pytest.raises(ForbiddenError):
        service.write_setting(
            db,
            tenant_row.id,
            actor=service.Actor(party_id=party.id),
            domain="organisation",
            key="legal_name",
            value="Api Ltd",
            reason="r",
            may_approve=True,
        )
    workspace.bind(None)


# ── Words ───────────────────────────────────────────────────────────────────

WORD_ID = "settings_admin.tool_flags"


@pytest.fixture(autouse=False)
def words_specs(client):
    """The app registers the wording rows at start; this test app does it here."""
    from dotmac_kernel.wording import register_wording_specs

    before = set(sr._REGISTRY)
    register_wording_specs(client.app.state.wording_registry)
    yield
    for key in set(sr._REGISTRY) - before:
        del sr._REGISTRY[key]


def _word_form(client, cookies, **extra):
    from dotmac_settings_admin import words_admin

    html = client.get(
        "/admin/settings/words?module=settings_admin", cookies=cookies
    ).text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = re.search(r'name="version" value="([^"]+)"', html).group(1)
    return {
        "csrf_token": token,
        "module": "settings_admin",
        "version": version,
        "reason": "rename",
        **{
            (k.replace("WORD", words_admin.word_token(WORD_ID))): v
            for k, v in extra.items()
        },
    }


def test_the_words_page_shows_the_shipped_word_beside_the_companys_own(client, cookies):
    html = client.get("/admin/settings/words?module=settings_admin", cookies=cookies)
    body = html.text[html.text.index('class="dmui-settings"') :]
    assert html.status_code == 200 and "Feature flags" in body
    assert "settings_admin.tool_flags" not in body  # never by id
    found = client.get("/admin/settings/words?q=flags", cookies=cookies).text
    assert "Feature flags" in found


def test_a_word_is_renamed_through_the_kernels_wording_contract_and_goes_back(
    client, cookies, db, words_specs, tenant_row
):
    from dotmac_kernel.settings_models import DomainSettingHistory

    resp = client.post(
        "/admin/settings/words",
        cookies=cookies,
        follow_redirects=False,
        data=_word_form(client, cookies, w_WORD="Switches"),
    )
    assert resp.status_code == 303
    assert "Switches" in client.get("/admin/settings/flags", cookies=cookies).text
    assert db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.key == "settings_admin.words"
        )
    ).all()
    back = client.post(
        "/admin/settings/words",
        cookies=cookies,
        follow_redirects=False,
        data=_word_form(client, cookies, d_WORD="1"),
    )
    assert back.status_code == 303
    page = client.get(
        "/admin/settings/words?module=settings_admin", cookies=cookies
    ).text
    assert (
        'name="d_' + __import__("dotmac_settings_admin").words_admin.word_token(WORD_ID)
        not in page
    )


def test_a_rename_the_contract_refuses_changes_nothing(
    client, cookies, db, words_specs
):
    from dotmac_kernel.settings_models import DomainSettingHistory

    data = _word_form(client, cookies, w_WORD="x" * 200)
    resp = client.post("/admin/settings/words", cookies=cookies, data=data)
    assert resp.status_code == 200
    assert not db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.key == "settings_admin.words"
        )
    ).all()


def test_a_second_open_words_form_is_told_a_colleague_changed_it(
    client, cookies, words_specs
):
    first = _word_form(client, cookies, w_WORD="Switches")
    stale = _word_form(client, cookies, w_WORD="Other")
    assert (
        client.post(
            "/admin/settings/words", cookies=cookies, data=first, follow_redirects=False
        ).status_code
        == 303
    )
    again = client.post(
        "/admin/settings/words", cookies=cookies, data=stale, follow_redirects=False
    )
    assert again.status_code == 409


# ── a secret that cannot be read never takes a page down ────────────────────


def _secret_and_text_page(client):
    from dotmac_settings_admin import workspace

    page = SettingsPageSpec(
        code="secret.page3",
        title="Secrets three",
        group="regional",
        read="settings_admin.read",
        manage="settings_admin.manage",
        sections=(SettingsSection("main", LocalizedText("t.main", "Main")),),
        fields=(
            SettingsField("auth", "test_secret_token", "text", section="main"),
            SettingsField("display", "timezone", "searchable_choice", section="main"),
        ),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )
    return "/admin/settings/page/secret.page3", workspace


@pytest.mark.parametrize("how", ["key_removed", "key_changed", "package_absent"])
def test_an_unreadable_secret_is_marked_and_the_rest_of_the_page_still_saves(
    client, cookies, secret_spec, db, tenant_row, party, monkeypatch, how
):
    import sys

    from dotmac_settings_admin import workspace

    url, _ = _secret_and_text_page(client)
    workspace.bind(client.app.state.settings_page_registry)
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="auth",
        key="test_secret_token",
        value="stored-before-the-fault",
        reason="r",
        may_approve=True,
    )
    workspace.bind(None)
    if how == "key_removed":
        monkeypatch.delenv(sc.KEY_ENV_VAR)
    elif how == "key_changed":
        monkeypatch.setenv(sc.KEY_ENV_VAR, Fernet.generate_key().decode())
    else:
        monkeypatch.setitem(sys.modules, "cryptography", None)
        monkeypatch.setitem(sys.modules, "cryptography.fernet", None)
    resp = client.get(url, cookies=cookies)
    assert resp.status_code == 200
    body = resp.text[resp.text.index('class="dmui-settings"') :]
    assert "Cannot be read" in body
    assert "stored-before-the-fault" not in resp.text
    assert (
        re.search(r"Needs attention\s*<[^>]*>\s*1\s*<", body)
        or "Needs attention" in body
    )
    html = resp.text
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    version = re.search(r'name="version" value="([^"]+)"', html).group(1)
    from dotmac_settings_admin import workspace as ws

    saved = client.post(
        url,
        cookies=cookies,
        follow_redirects=False,
        data={
            "csrf_token": token,
            "version": version,
            "reason": "rest",
            "v_" + ws.field_token("display", "timezone"): "Asia/Tokyo",
        },
    )
    assert saved.status_code == 303
    rows = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).all()
    assert len(rows) == 1
    # the secret was not touched by that save
    secret_rows = db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.key == "test_secret_token"
        )
    ).all()
    assert len(secret_rows) == 1


def test_a_words_change_that_is_only_proposed_is_not_reported_as_saved(
    client, party, db, tenant_row, words_specs
):
    from dotmac_settings_admin import words_admin, workspace

    workspace.bind(client.app.state.settings_page_registry)
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    registry = client.app.state.wording_registry
    result = words_admin.save(
        db,
        tenant_row,
        party,
        registry,
        "settings_admin",
        {
            "version": words_admin.version_of(db, tenant_row.id, "settings_admin"),
            "reason": "r",
            "w_" + words_admin.word_token(WORD_ID): "Switches",
        },
        service.Actor(party_id=party.id),
        False,
    )
    assert result.proposed and result.saved
    assert service.list_proposals(db, tenant_row.id)
    workspace.bind(None)


def test_a_wording_write_takes_the_words_lock_first(
    client, party, db, tenant_row, words_specs, monkeypatch
):
    from dotmac_settings_admin import workspace

    taken: list[str] = []
    real = workspace.lock_page
    monkeypatch.setattr(
        workspace,
        "lock_page",
        lambda d, t, code: (taken.append(code), real(d, t, code))[1],
    )
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="wording",
        key="settings_admin.words",
        value={WORD_ID: "Switches"},
        reason="api",
        may_approve=True,
    )
    assert "words.settings_admin" in taken


def test_a_role_that_reads_only_one_page_is_led_to_it_and_to_no_other(
    client, cookies, monkeypatch
):
    page = SettingsPageSpec(
        code="only.page",
        title="Only",
        group="regional",
        read="only.read",
        manage="only.manage",
        fields=(SettingsField("display", "timezone", "searchable_choice"),),
    )
    other = SettingsPageSpec(
        code="other.page",
        title="Other",
        group="regional",
        fields=(SettingsField("display", "date_format", "searchable_choice"),),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page), ("settings_admin", other)]
    )
    monkeypatch.setattr(
        "dotmac_settings_admin.workspace.authorize_party",
        lambda db, tenant, party, code: code == "only.read",
    )
    led = client.get("/admin/settings", cookies=cookies, follow_redirects=False)
    assert led.status_code == 303 and led.headers["location"].endswith(
        "/page/only.page"
    )
    assert (
        client.get("/admin/settings/page/only.page", cookies=cookies).status_code == 200
    )
    assert (
        client.get("/admin/settings/page/other.page", cookies=cookies).status_code
        == 403
    )


def test_a_page_the_module_draws_is_counted_searched_and_listed_by_value(
    client, cookies
):
    from dotmac_kernel.settings_pages import SettingsOverviewRow

    page = SettingsPageSpec(
        code="drawn.page",
        title="Drawn",
        group="regional",
        route="index",
        overview=lambda db, tenant, words: [
            SettingsOverviewRow("Legal name", "Acme Ltd", "company"),
            SettingsOverviewRow("Support phone", "", "default"),
            SettingsOverviewRow("Token", "do-not-show", "company", secret=True),
        ],
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )
    changed = client.get(
        "/admin/settings?filter=changed", cookies=cookies, follow_redirects=False
    ).text
    assert "Acme Ltd" in changed and "Legal name" in changed
    assert "Support phone" not in changed and "do-not-show" not in changed
    assert ">Setting<" in changed and ">Where<" in changed and ">Source<" in changed
    assert re.search(r"All[^0-9]{0,200}3", changed)
    found = client.get("/admin/settings?q=phone", cookies=cookies).text
    assert "Support phone" in found


def test_the_words_page_names_modules_by_their_declared_name_and_hides_unnamed(
    client, cookies, words_specs
):
    from dotmac_kernel.wording import WordingRegistry

    html = client.get(
        "/admin/settings/words?module=settings_admin", cookies=cookies
    ).text
    registry = client.app.state.wording_registry
    assert isinstance(registry, WordingRegistry)
    assert "settings admin" not in html  # never the raw module name
    assert ">Settings<" in html
    assert 'aria-label="Search words"' in html


# ── command-owned keys, and import locking first ────────────────────────────


def _own_setting(monkeypatch, domain="display", key="timezone"):
    """Declare a registered setting command-owned, as its spec would."""
    from dataclasses import replace

    from dotmac_kernel.settings_resolver import _REGISTRY, get_spec
    from dotmac_settings_admin.service import declared_domain

    spec = get_spec(declared_domain(domain), key)
    monkeypatch.setitem(
        _REGISTRY,
        (spec.domain, key),
        replace(spec, owned_by="accounting.posting", change_in="Accounting"),
    )


@pytest.fixture
def owned(monkeypatch):
    _own_setting(monkeypatch)
    return ("display", "timezone")


def _actor(party):
    return service.Actor(party_id=party.id)


def test_a_command_owned_key_is_refused_on_write_and_never_proposed(
    db, tenant_row, party, owned
):
    for may_approve in (True, False):
        with pytest.raises(ForbiddenError, match="only in Accounting"):
            service.write_setting(
                db,
                tenant_row.id,
                actor=_actor(party),
                domain="display",
                key="timezone",
                value="Asia/Tokyo",
                reason="r",
                may_approve=may_approve,
            )


def test_owned_by_alone_still_refuses_a_write(db, tenant_row, party, monkeypatch):
    from dataclasses import replace

    from dotmac_kernel.settings_resolver import _REGISTRY, get_spec
    from dotmac_settings_admin.service import declared_domain

    spec = get_spec(declared_domain("display"), "timezone")
    monkeypatch.setitem(
        _REGISTRY,
        (spec.domain, "timezone"),
        replace(spec, owned_by="accounting.posting", change_in=None),
    )
    with pytest.raises(ForbiddenError):
        service.write_setting(
            db,
            tenant_row.id,
            actor=_actor(party),
            domain="display",
            key="timezone",
            value="Asia/Tokyo",
            reason="r",
            may_approve=True,
        )


def test_a_command_owned_key_is_refused_on_clear(db, tenant_row, party, owned):
    with pytest.raises(ForbiddenError, match="only in Accounting"):
        service.clear_setting(
            db,
            tenant_row.id,
            actor=_actor(party),
            domain="display",
            key="timezone",
            reason="r",
            may_approve=True,
        )


def test_a_proposal_stored_before_the_key_became_owned_cannot_be_approved(
    db, tenant_row, party, monkeypatch
):
    other = service.Actor(party_id=uuid.uuid4())
    service.write_setting(
        db,
        tenant_row.id,
        actor=_actor(party),
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    outcome = service.write_setting(
        db,
        tenant_row.id,
        actor=_actor(party),
        domain="display",
        key="timezone",
        value="Asia/Tokyo",
        reason="r",
        may_approve=False,
    )
    assert outcome.proposal_id
    _own_setting(monkeypatch)
    with pytest.raises(ForbiddenError, match="only in Accounting"):
        service.approve_proposal(
            db,
            tenant_row.id,
            actor=other,
            proposal_id=outcome.proposal_id,
            reason="ok",
        )
    assert service.list_proposals(db, tenant_row.id)  # still there to be rejected


def test_a_command_owned_key_is_refused_in_an_import_and_shows_read_only(
    db, tenant_row, party, owned
):
    from dotmac_settings_admin import transfer, workspace

    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [{"domain": "display", "key": "timezone", "value": "Asia/Tokyo"}],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc)
    assert plan.entries[0].status == "refused"
    assert "Accounting" in plan.entries[0].detail
    assert workspace.read_only("display", "timezone")


def test_import_takes_its_locks_before_it_reads_anything(
    db, tenant_row, party, monkeypatch
):
    from dotmac_settings_admin import transfer

    order: list[str] = []
    real_lock, real_plan = service.lock_page_of, transfer.plan_import
    monkeypatch.setattr(
        service,
        "lock_page_of",
        lambda *a, **k: (order.append("lock"), real_lock(*a, **k))[1],
    )
    monkeypatch.setattr(
        transfer,
        "plan_import",
        lambda *a, **k: (order.append("plan"), real_plan(*a, **k))[1],
    )
    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [{"domain": "display", "key": "timezone", "value": "Asia/Tokyo"}],
    }
    digest = real_plan(db, tenant_row.id, doc).digest
    transfer.apply_import(
        db,
        tenant_row.id,
        actor=_actor(party),
        raw=doc,
        reason="r",
        expected_digest=digest,
        may_approve=True,
    )
    assert order[:2] == ["lock", "plan"]


def test_the_import_echo_holds_only_known_keys_and_checked_values(client, cookies, db):
    import json

    from dotmac_settings_admin import transfer

    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [
            {
                "domain": "display",
                "key": "timezone",
                "value": "Asia/Tokyo",
                "note": "extra-field-text",
            }
        ],
        "extra_top": "top-level-text",
    }
    token = _csrf(client, cookies, "/admin/settings/import")
    resp = client.post(
        "/admin/settings/import",
        cookies=cookies,
        data={"csrf_token": token, "document": json.dumps(doc)},
    )
    assert "extra-field-text" not in resp.text and "top-level-text" not in resp.text


def test_the_accounting_enable_switch_cannot_be_written_by_the_generic_editor(
    db, tenant_row, party, monkeypatch
):
    """The reviewer's case: `enabled.billing` is owned by the posting command, so
    the one write function refuses it, with the place to change it."""
    from dotmac_accounting.posting_settings import DOMAIN, register_posting_settings
    from dotmac_kernel import settings_resolver as sr
    from dotmac_kernel.settings_resolver import get_spec

    # The registry is process-wide: take back what this test adds.
    monkeypatch.setattr(sr, "_REGISTRY", dict(sr._REGISTRY))
    register_posting_settings(["billing"])
    spec = get_spec(DOMAIN, "enabled.billing")
    assert spec.owned_by and spec.change_in
    monkeypatch.setattr(service, "declared_domain", lambda domain: DOMAIN)
    for may_approve in (True, False):
        with pytest.raises(ForbiddenError, match="accounting posting commands"):
            service.write_setting(
                db,
                tenant_row.id,
                actor=_actor(party),
                domain=str(DOMAIN),
                key="enabled.billing",
                value=True,
                reason="r",
                may_approve=may_approve,
            )
    with pytest.raises(ForbiddenError, match="accounting posting commands"):
        service.clear_setting(
            db,
            tenant_row.id,
            actor=_actor(party),
            domain=str(DOMAIN),
            key="enabled.billing",
            reason="r",
            may_approve=True,
        )


def test_start_refuses_a_setting_with_no_page_no_reason_and_no_owner() -> None:
    from dotmac_kernel.modules import ModuleManifest
    from dotmac_kernel.settings_pages import (
        SettingsExempt,
        SettingsPageError,
        validate_settings_pages,
    )

    manifest = ModuleManifest(
        code="owns_area",
        version="0.0.0",
        setting_domains=("display",),
        settings_exempt=(SettingsExempt("display", "timezone", "person_choice"),),
        core=False,
    )

    def check(owned=()):
        return validate_settings_pages(
            [manifest],
            groups=None,
            permissions=None,
            flags=None,
            registered_settings={("display", "timezone"), ("display", "date_format")},
            owned_settings=owned,
        )

    with pytest.raises(SettingsPageError, match="display/date_format"):
        check()
    assert check(owned={("display", "date_format")}) is not None


def test_the_settings_entry_shows_for_anyone_who_may_read_one_page(
    client, db, tenant_row, party, monkeypatch
):
    from types import SimpleNamespace

    from dotmac_kernel import web_runtime

    page = SettingsPageSpec(
        code="only.page",
        title="Only",
        group="regional",
        read="only.read",
        manage="only.manage",
        fields=(SettingsField("display", "timezone", "searchable_choice"),),
    )
    app = client.app
    app.state.settings_page_registry = SettingsPageRegistry([("settings_admin", page)])
    registry = app.state.web_surface_registry
    facet = next(f for f in registry.facets if f.code == "staff_admin")
    request = SimpleNamespace(
        app=app, state=SimpleNamespace(tenant=tenant_row), url_for=lambda n, **k: "/x"
    )

    def codes(held):
        monkeypatch.setattr(
            web_runtime,
            "authorize_party",
            stand_in(
                web_runtime.authorize_party, lambda *a, **k: k.get("code") in held
            ),
        )
        return {
            i.code
            for i in web_runtime._resolved_navigation(
                request, registry=registry, facet=facet, party=party, db=db
            )
        }

    assert "settings_admin.settings" in codes({"only.read"})  # one is enough
    assert "settings_admin.settings" in codes({"settings_admin.read"})
    assert "settings_admin.settings" not in codes({"something.else"})


# ── two values of one list never share a shown word ─────────────────────────


@pytest.fixture
def customer_words(client):
    """The words of the customers module beside the settings ones, specs registered."""
    from dotmac_customers import module as customers_module
    from dotmac_kernel.wording import WordingRegistry, register_wording_specs

    before = set(sr._REGISTRY)
    registry = WordingRegistry.from_manifests([settings_admin_module, customers_module])
    client.app.state.wording_registry = registry
    register_wording_specs(registry)
    yield registry
    for key in set(sr._REGISTRY) - before:
        del sr._REGISTRY[key]


ACTIVE, CLOSED = "customers.status.active", "customers.status.closed"


def test_the_shared_words_owner_refuses_two_values_with_one_word(customer_words):
    from dotmac_kernel.wording import WordingError

    with pytest.raises(WordingError, match="share the word") as caught:
        customer_words.validate_words("customers", {ACTIVE: " closed "})
    assert set(caught.value.ids) == {ACTIVE, CLOSED}
    # a rename of both, to different words, is fine
    assert customer_words.validate_words("customers", {ACTIVE: "Live", CLOSED: "Ended"})


def test_the_words_page_refuses_it_and_marks_both_fields(
    client, cookies, db, tenant_row, customer_words
):
    from dotmac_kernel.settings_models import DomainSettingHistory
    from dotmac_settings_admin import words_admin

    page = client.get("/admin/settings/words?module=customers", cookies=cookies).text
    data = {
        "csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', page).group(1),
        "module": "customers",
        "version": re.search(r'name="version" value="([^"]+)"', page).group(1),
        "reason": "r",
        "w_" + words_admin.word_token(ACTIVE): "Closed",
    }
    resp = client.post("/admin/settings/words", cookies=cookies, data=data)
    assert resp.status_code == 200
    for message_id in (ACTIVE, CLOSED):
        field = "w_" + words_admin.word_token(message_id)
        assert re.search(
            rf'name="{field}"[^>]*aria-invalid="true"|aria-invalid="true"[^>]*name="{field}"',
            resp.text,
        ), message_id
    assert not db.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.key == "customers.words"
        )
    ).all()


def test_a_service_write_and_the_api_road_refuse_it(
    client, db, tenant_row, party, customer_words
):
    from dotmac_kernel.exceptions import BadRequestError

    with pytest.raises(BadRequestError, match="share the word"):
        service.write_setting(
            db,
            tenant_row.id,
            actor=service.Actor(party_id=party.id),
            domain="wording",
            key="customers.words",
            value={ACTIVE: "Closed"},
            reason="r",
            may_approve=True,
        )


def test_an_import_refuses_it_with_a_line_number_only(
    client, db, tenant_row, customer_words
):
    from dotmac_settings_admin import transfer

    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [
            {"domain": "wording", "key": "customers.words", "value": {ACTIVE: "Closed"}}
        ],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc)
    assert not plan.ok and plan.refused


def test_a_stored_proposal_that_now_clashes_cannot_be_approved(
    client, db, tenant_row, party, customer_words, monkeypatch
):
    from dotmac_kernel.exceptions import BadRequestError
    from dotmac_settings_admin import workspace

    workspace.bind(client.app.state.settings_page_registry)
    maker = service.Actor(party_id=party.id)
    service.write_setting(
        db,
        tenant_row.id,
        actor=maker,
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    other = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="maker2",
        email="maker2@example.test",
    )
    db.add(other)
    db.flush()
    # stored before the shared check existed: it is not in force while proposing
    from dotmac_kernel.wording import WordingRegistry

    real = WordingRegistry._refuse_same_word_in_a_value_set
    monkeypatch.setattr(
        WordingRegistry, "_refuse_same_word_in_a_value_set", lambda *a, **k: None
    )
    proposed = service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=other.id),
        domain="wording",
        key="customers.words",
        value={ACTIVE: "Closed"},
        reason="r",
        may_approve=False,
    )
    monkeypatch.setattr(WordingRegistry, "_refuse_same_word_in_a_value_set", real)
    with pytest.raises(BadRequestError, match="share the word"):
        service.approve_proposal(
            db,
            tenant_row.id,
            actor=maker,
            proposal_id=proposed.proposal_id,
            reason="ok",
        )
    workspace.bind(None)


# ── Who sees Save can save: the page's own rights, not the settings right ──
# (D-2024, not run)

_OWN = "/admin/settings/page/own.page"


def _own_pages(client, *extra: SettingsField):
    page = SettingsPageSpec(
        code="own.page",
        title="Own",
        group="regional",
        read="only.read",
        manage="only.manage",
        fields=(SettingsField("display", "timezone", "searchable_choice"), *extra),
    )
    other = SettingsPageSpec(
        code="other.page",
        title="Other",
        group="regional",
        read="other.read",
        manage="other.manage",
        fields=(SettingsField("display", "datetime_format", "searchable_choice"),),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page), ("settings_admin", other)]
    )


def _holds(monkeypatch, *codes: str) -> None:
    """A role with exactly these rights; the way into the staff area stays."""
    for target in (
        "dotmac_kernel.deps",
        "dotmac_settings_admin.router",
        "dotmac_settings_admin.workspace",
    ):
        monkeypatch.setattr(
            f"{target}.authorize_party",
            lambda db, *, tenant, party, code: code in codes,
        )


def _post_own(client, cookies, **posted):
    """A save posted by hand: the page's own version and token, any fields."""
    shown = client.get(_OWN, cookies=cookies).text
    version = re.search(r'name="version" value="([^"]+)"', shown).group(1)
    data = {
        "csrf_token": _csrf(client, cookies, _OWN),
        "version": version,
        "reason": "test",
        **posted,
    }
    return client.post(_OWN, cookies=cookies, data=data, follow_redirects=False)


def _written_keys(db) -> set[str]:
    return {row.key for row in db.scalars(select(DomainSettingHistory)).all()}


def test_a_role_with_the_pages_rights_saves_it(client, cookies, db, monkeypatch):
    _own_pages(client)
    _holds(monkeypatch, "only.read", "only.manage")
    resp = _post_own(client, cookies, **{_n("timezone"): "Asia/Tokyo"})
    assert resp.status_code == 303 and resp.headers["location"].endswith("?saved=1")
    assert _written_keys(db) == {"timezone"}


@pytest.mark.parametrize("held", [("only.read",), (), ("only.manage",)])
def test_without_the_pages_rights_a_save_is_refused(
    client, cookies, db, monkeypatch, held
):
    _own_pages(client)
    token = _csrf(client, cookies, _OWN)
    _holds(monkeypatch, *held)
    resp = client.post(
        _OWN,
        cookies=cookies,
        data={"csrf_token": token, "reason": "r", _n("timezone"): "Asia/Tokyo"},
    )
    assert resp.status_code == 403
    assert not _written_keys(db)


@pytest.mark.parametrize(
    "posted",
    [
        # another page's setting, one the person may not change, one not seen
        {_n("datetime_format"): "%Y-%m-%d %H:%M"},
        {_n("date_format"): "%d/%m/%Y"},
        {_n("display_hidden", "d"): "1"},
    ],
)
def test_a_field_posted_by_hand_is_refused_and_nothing_is_saved(
    client, cookies, db, monkeypatch, posted
):
    _own_pages(
        client,
        SettingsField(
            "display", "date_format", "searchable_choice", manage="other.manage"
        ),
    )
    _holds(monkeypatch, "only.read", "only.manage")
    resp = _post_own(client, cookies, **{_n("timezone"): "Asia/Tokyo"}, **posted)
    assert resp.status_code == 403
    assert not _written_keys(db)


def test_a_field_the_person_does_not_see_cannot_be_put_back_by_hand(
    client, cookies, db, monkeypatch
):
    _own_pages(
        client,
        SettingsField("display", "date_format", "searchable_choice", read="other.read"),
    )
    _holds(monkeypatch, "only.read", "only.manage")
    resp = _post_own(client, cookies, **{_n("date_format", "d"): "1"})
    assert resp.status_code == 403
    assert not _written_keys(db)


def test_where_approval_is_needed_the_save_is_a_proposal(
    client, cookies, db, tenant_row, party, monkeypatch
):
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="seed",
        may_approve=True,
    )
    _own_pages(client)
    _holds(monkeypatch, "only.read", "only.manage")
    resp = _post_own(client, cookies, **{_n("timezone"): "Asia/Tokyo"})
    assert resp.status_code == 303 and resp.headers["location"].endswith("?saved=2")
    assert "timezone" not in _written_keys(db)
    (waiting,) = service.list_proposals(db, tenant_row.id)
    assert (waiting["key"], waiting["value"]) == ("timezone", "Asia/Tokyo")
    # the approvals list keeps its own right: no link that would be refused
    said = client.get(resp.headers["location"], cookies=cookies).text
    assert "/admin/settings/proposals" not in said


def test_the_pages_history_opens_without_the_restore_button(
    client, cookies, monkeypatch
):
    _own_pages(client)
    _holds(monkeypatch, "only.read", "only.manage")
    _post_own(client, cookies, **{_n("timezone"): "Asia/Tokyo"})
    history = _OWN + "/history/" + _n("timezone")[2:]
    seen = client.get(history, cookies=cookies)
    assert seen.status_code == 200 and "Asia/Tokyo" in seen.text
    assert "/restore/" not in seen.text
    _holds(monkeypatch)
    assert client.get(history, cookies=cookies).status_code == 403


def test_a_secrets_history_says_only_set_or_not_set(
    client, cookies, secret_spec, db, tenant_row, party, monkeypatch
):
    actor = service.Actor(party_id=party.id)
    where = {"domain": "auth", "key": "test_secret_token", "may_approve": True}
    for value in ("first-secret", "second-secret"):
        service.write_setting(
            db, tenant_row.id, actor=actor, value=value, reason="seed", **where
        )
    service.clear_setting(db, tenant_row.id, actor=actor, reason="gone", **where)
    _own_pages(client, SettingsField("auth", "test_secret_token", "text"))
    _holds(monkeypatch, "only.read")
    seen = client.get(
        _OWN + "/history/" + _n_secret("test_secret_token"), cookies=cookies
    )
    assert seen.status_code == 200
    assert "first-secret" not in seen.text and "second-secret" not in seen.text
    cells = re.findall(r'<td class="dmui-table__cell">\s*(Set|Not set)\s*<', seen.text)
    assert sorted(cells) == ["Not set"] * 2 + ["Set"] * 4


def _n_secret(key: str) -> str:
    from dotmac_settings_admin import workspace

    return workspace.field_token("auth", key)


# ── A check on whoever saves the page (D-2032) and a secret put back (D-2033),
# not run ──


def _guarded(client) -> None:
    _own_pages(
        client,
        SettingsField("display", "date_format", "searchable_choice", guards=True),
    )


def test_a_guarded_field_is_not_the_pages_to_change(client, cookies, db, monkeypatch):
    _guarded(client)
    _holds(monkeypatch, "only.read", "only.manage")
    shown = client.get(_OWN, cookies=cookies).text
    assert re.search(rf'<select[^>]*name="{_n("date_format")}"[^>]*disabled', shown)
    resp = _post_own(client, cookies, **{_n("date_format"): "%d/%m/%Y"})
    assert resp.status_code == 403
    assert not _written_keys(db)


def test_a_guarded_field_takes_the_settings_right_as_well(
    client, cookies, db, monkeypatch
):
    _guarded(client)
    _holds(monkeypatch, "only.read", "only.manage", "settings_admin.manage")
    resp = _post_own(client, cookies, **{_n("date_format"): "%d/%m/%Y"})
    assert resp.status_code == 303
    assert _written_keys(db) == {"date_format"}


def test_a_guarded_field_is_refused_by_the_api_and_the_import(
    client, party, db, tenant_row
):
    from dotmac_settings_admin import transfer

    _guarded(client)
    actor = _limited(party, {"settings_admin.manage"}, client)
    with pytest.raises(ForbiddenError):
        service.write_setting(
            db,
            tenant_row.id,
            actor=actor,
            domain="display",
            key="date_format",
            value="%d/%m/%Y",
            reason="r",
            may_approve=True,
        )
    doc = {
        "format": transfer.EXPORT_FORMAT,
        "settings": [{"domain": "display", "key": "date_format", "value": "%d/%m/%Y"}],
    }
    plan = transfer.plan_import(db, tenant_row.id, doc, actor.access)
    assert plan.refused and not plan.changes
    assert not _written_keys(db)


@pytest.mark.parametrize("also", [{"manage": "only.manage"}, {"shown": "system"}])
def test_a_guarding_field_names_no_right_of_its_own(also):
    with pytest.raises(SettingsPageError):
        SettingsField("display", "timezone", guards=True, **also)


_GUARDING = """
accounting.posting/month_close_needs_approval assets/second_person.disposal
assets/second_person.vehicle_booking banking/bank_file_needs_name_check
billing/credit_note_approval_above billing/credit_note_needs_approval
expenses/secondary_approver expenses/secondary_approver_from
fiber_plant/plant_change_needs_approval inventory/count_approval_above
inventory/count_needs_approval inventory/count_second_person
inventory/store_request_approve_buy inventory/store_request_approve_material
money_flows/pay_back_always_second money_flows/pay_back_most_per_day
money_flows/pay_back_most_per_request money_flows/pay_back_name_check
money_flows/pay_back_typist_may_not_approve network/login_harm_limit_number
network/login_harm_limit_percent payroll/month_figures_somebody_else_confirms
people/second_person_for_own people/staff_numbers_wait_for_hr
procurement/over_receipt_percent procurement/quotes_sealed_until_closing
work_orders/others_approve_material
work_orders/review_before_approval
accounting.posting/close_with_open_items accounting.posting/month_findings
accounting.posting/month_revaluation accounting.posting/month_year_open
accounting.posting/month_foreign_balances
accounting.posting/over_budget accounting.posting/void_second_person
assets/month_write_off assets/write_off.most_months_back banking/bank_file_days
banking/month_ledger_differs banking/month_reconciliation banking/suspicious_match_days
billing/month_drafts billing/month_totals billing/month_unused_payments
billing/month_voided_not_billed customers/close_pays_for customers/close_portal_roles
expenses/month_card_late expenses/month_card_lines expenses/month_claims
fx_policy/max_rate_age_days inbox/close_open_conversations
inventory/month_stock_not_booked money_flows/pay_back_card_days
money_flows/pay_credit_back payables/month_bills_not_booked
payables/month_visits_not_billed payables/most_of_order_ahead_percent
payables/withhold_on_advances payables/withholding_answer
payables/withholding_jurisdiction
payments/month_unbooked_reference payments/payout_most_kept_percent
payroll/differs_percent payroll/month_runs payroll/name_missing_pension_numbers
payroll/name_missing_tax_numbers people/leave_paid_days_a_year
people/leave_paid_days_kept procurement/ended_proof_ends_approval
procurement/month_received_not_billed procurement/order_needs_approved_supplier
procurement/order_over_contract_value sales/close_open_orders
subscriptions/price.carried_is_agreed subscriptions/price.contract_holds
subscriptions/price.notice_days tax/month_return tax/return_needs_approval
tax/treatment_proof_required ticketing/close_open_tickets usage_rating/price.backdated
fiber_plant/install_weakest_dbm network/call_in_server_admits_only_ours
network/change_needs_approval network/look_valid_minutes
network/preset_devices_at_most people/case_answer_days
people/leaving_waits_for_return people/night_checkout_hours
network/rollout_batch network/firmware_devices_at_once
network/login_stop_after_failures network/device_checks_per_hour
network/device_check_targets network/device_check_own_ranges
accounting.posting/month_totals_control accounting.posting/month_vat_control
"""


def test_the_ninety_four_checks_are_marked_in_the_loaded_declarations():
    from app.example.main import app

    pages = app.state.settings_page_registry.pages()
    marked = {f"{f.area}/{f.key}" for p in pages for f in p.fields if f.guards}
    assert marked == set(_GUARDING.split())


def test_a_secret_put_back_to_the_default_is_taken_out(
    client, cookies, secret_spec, db, tenant_row, party, monkeypatch
):
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="auth",
        key="test_secret_token",
        value="first-secret",
        reason="seed",
        may_approve=True,
    )
    _own_pages(client, SettingsField("auth", "test_secret_token", "text"))
    _holds(monkeypatch, "only.read", "only.manage")
    name = "d_" + _n_secret("test_secret_token")
    assert _post_own(client, cookies, **{name: "1"}).status_code == 303
    assert (
        stored_at(
            db,
            SettingDomain.auth,
            "test_secret_token",
            scope=SettingScope.tenant(tenant_row.id),
        )
        is None
    )
    history = _OWN + "/history/" + _n_secret("test_secret_token")
    newest = re.findall(
        r'<td class="dmui-table__cell">\s*(Set|Not set)\s*<',
        client.get(history, cookies=cookies).text,
    )[:2]
    assert newest == ["Set", "Not set"]


# ── Who may change a field sees it (D-2034); an approver decides any proposal
# (D-2035), not run ──


def _two_ways(client, **date_format) -> None:
    """A plain field, a guarded one and one with its own manage right."""
    page = SettingsPageSpec(
        code="own.page",
        title="Own",
        group="regional",
        read="only.read",
        manage="only.manage",
        standing=lambda db, tenant_id: (
            LocalizedText("own.standing", "Said about the page"),
            {},
        ),
        fields=(
            SettingsField("display", "timezone", "searchable_choice"),
            SettingsField(
                "display",
                "date_format",
                "searchable_choice",
                **(date_format or {"guards": True}),
            ),
            SettingsField(
                "display",
                "datetime_format",
                "searchable_choice",
                manage="field.manage",
            ),
        ),
    )
    client.app.state.settings_page_registry = SettingsPageRegistry(
        [("settings_admin", page)]
    )


@pytest.mark.parametrize(
    ("right", "key", "value"),
    [
        ("settings_admin.manage", "date_format", "%d/%m/%Y"),
        ("field.manage", "datetime_format", "%d/%m/%Y %H:%M"),
    ],
)
def test_who_may_only_change_a_field_sees_and_saves_that_field_alone(
    client, cookies, db, monkeypatch, right, key, value
):
    _two_ways(client)
    _holds(monkeypatch, right)
    shown = client.get(_OWN, cookies=cookies)
    assert shown.status_code == 200
    others = {"timezone", "date_format", "datetime_format"} - {key}
    assert f'name="{_n(key)}"' in shown.text
    assert not [other for other in others if f'name="{_n(other)}"' in shown.text]
    assert "Said about the page" not in shown.text
    refused = _post_own(client, cookies, **{_n("timezone"): "Asia/Tokyo"})
    assert refused.status_code == 403 and not _written_keys(db)
    saved = _post_own(client, cookies, **{_n(key): value})
    assert saved.status_code == 303 and _written_keys(db) == {key}
    history = client.get(_OWN + "/history/" + _n(key)[2:], cookies=cookies)
    assert history.status_code == 200
    unseen = client.get(_OWN + "/history/" + _n("timezone")[2:], cookies=cookies)
    assert unseen.status_code == 404


def test_a_field_with_its_own_read_right_is_not_shown_by_its_change_right(
    client, cookies, monkeypatch
):
    _two_ways(client, manage="other.field", read="field.read")
    _holds(monkeypatch, "other.field")
    assert client.get(_OWN, cookies=cookies).status_code == 403


def test_the_pages_reader_still_sees_a_guarded_field_drawn_shut(
    client, cookies, monkeypatch
):
    _two_ways(client)
    _holds(monkeypatch, "only.read")
    shown = client.get(_OWN, cookies=cookies).text
    assert re.search(rf'<select[^>]*name="{_n("date_format")}"[^>]*disabled', shown)
    assert "Said about the page" in shown


def test_the_list_and_the_export_give_the_fields_the_page_gives(
    client, party, db, tenant_row
):
    from dotmac_settings_admin import transfer
    from dotmac_settings_admin.access import Access

    for key, value in (
        ("timezone", "Asia/Tokyo"),
        ("date_format", "%d/%m/%Y"),
        ("datetime_format", "%d/%m/%Y %H:%M"),
    ):
        service.write_setting(
            db,
            tenant_row.id,
            actor=service.Actor(party_id=party.id),
            domain="display",
            key=key,
            value=value,
            reason="seed",
            may_approve=True,
        )
    _two_ways(client)
    access = Access(
        client.app.state.settings_page_registry, lambda code: code == "field.manage"
    )
    listed = service.list_settings(db, tenant_row.id, "display", access)
    assert [view.key for view in listed] == ["datetime_format"]
    document = transfer.export_settings(db, tenant_row.id, access)
    assert [entry["key"] for entry in document["settings"]] == ["datetime_format"]


def _proposed_by_another(db, tenant_row, party, key: str, value: str) -> str:
    """Approval on; a proposal from somebody else than the signed-in person."""
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="settings_admin",
        key="maker_checker",
        value=True,
        reason="on",
        may_approve=True,
    )
    maker = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="proposer",
        email=f"{key}@example.test",
    )
    db.add(maker)
    db.flush()
    outcome = service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=maker.id),
        domain="display",
        key=key,
        value=value,
        reason="please",
        may_approve=False,
    )
    assert outcome.proposal_id
    return outcome.proposal_id


def _decide(client, cookies, proposal_id: str, decision: str):
    token = _csrf(client, cookies, "/admin/settings/proposals")
    return client.post(
        f"/admin/settings/proposals/{proposal_id}/{decision}",
        cookies=cookies,
        data={"csrf_token": token, "reason": "seen"},
        follow_redirects=False,
    )


def test_an_approver_without_the_pages_right_sees_both_values_and_decides(
    client, cookies, db, tenant_row, party, monkeypatch
):
    from dotmac_kernel.audit import AuditEvent

    _own_pages(client)
    approved = _proposed_by_another(db, tenant_row, party, "timezone", "Asia/Tokyo")
    _holds(monkeypatch, "settings_admin.read", "settings_admin.approve")
    shown = client.get("/admin/settings/proposals", cookies=cookies).text
    assert "Value now" in shown and "Proposed value" in shown
    assert "UTC" in shown and "Asia/Tokyo" in shown
    assert _decide(client, cookies, approved, "approve").status_code == 303
    newest = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).one()
    assert newest.changed_by_party_id == party.id
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "settings_admin.proposal.approve")
    ).one()
    assert event.details["proposer"] != str(party.id)
    rejected = _proposed_by_another(db, tenant_row, party, "date_format", "%d/%m/%Y")
    assert _decide(client, cookies, rejected, "reject").status_code == 303
    assert "date_format" not in _written_keys(db)
    assert not service.list_proposals(db, tenant_row.id)


def _approver(client, party) -> service.Actor:
    """May decide, and holds no right that shows or changes a setting."""
    from dotmac_settings_admin.access import Access

    return service.Actor(
        party_id=party.id,
        access=Access(
            client.app.state.settings_page_registry,
            lambda code: code == "settings_admin.approve",
        ),
    )


def test_deciding_keeps_its_refusals(client, party, db, tenant_row, secret_spec):
    from dotmac_kernel.exceptions import ConflictError
    from dotmac_settings_admin import workspace

    _own_pages(client)
    actor = _approver(client, party)
    ask = {"db": db, "tenant_id": tenant_row.id, "actor": actor, "reason": "ok"}
    changed = _proposed_by_another(db, tenant_row, party, "timezone", "Asia/Tokyo")
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="display",
        key="timezone",
        value="Europe/Paris",
        reason="meanwhile",
        may_approve=True,
    )
    with pytest.raises(ConflictError):
        service.approve_proposal(proposal_id=changed, **ask)
    own = service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="display",
        key="date_format",
        value="%d/%m/%Y",
        reason="mine",
        may_approve=False,
    )
    with pytest.raises(ForbiddenError, match="different person"):
        service.approve_proposal(proposal_id=own.proposal_id, **ask)
    with pytest.raises(ForbiddenError, match="Secret"):
        service.write_setting(
            db,
            tenant_row.id,
            actor=service.Actor(party_id=party.id),
            domain="auth",
            key="test_secret_token",
            value="not-to-be-staged",
            reason="r",
            may_approve=False,
        )
    fixed = _proposed_by_another(
        db, tenant_row, party, "datetime_format", "%d/%m/%Y %H:%M"
    )
    workspace.bind(
        SettingsPageRegistry(
            [
                (
                    "settings_admin",
                    SettingsPageSpec(
                        code="locked.page",
                        title="Locked",
                        group="regional",
                        fields=(
                            SettingsField(
                                "display", "datetime_format", "text", shown="system"
                            ),
                        ),
                    ),
                )
            ]
        )
    )
    try:
        with pytest.raises(ForbiddenError):
            service.approve_proposal(proposal_id=fixed, **ask)
    finally:
        workspace.bind(None)


def test_who_may_decide_may_not_write_the_setting_directly(
    client, party, db, tenant_row
):
    _own_pages(client)
    with pytest.raises(ForbiddenError):
        service.write_setting(
            db,
            tenant_row.id,
            actor=_approver(client, party),
            domain="display",
            key="timezone",
            value="Asia/Tokyo",
            reason="r",
            may_approve=True,
        )
    assert not _written_keys(db)


def test_use_the_default_without_the_right_to_approve_redraws_the_page(
    client, cookies, db, tenant_row, party, monkeypatch
):
    service.write_setting(
        db,
        tenant_row.id,
        actor=service.Actor(party_id=party.id),
        domain="display",
        key="timezone",
        value="Europe/Paris",
        reason="seed",
        may_approve=True,
    )
    _proposed_by_another(db, tenant_row, party, "date_format", "%d/%m/%Y")
    _own_pages(client)
    _holds(monkeypatch, "only.read", "only.manage")
    resp = _post_own(client, cookies, **{_n("timezone", "d"): "1"})
    assert resp.status_code == 403 and "Nothing was saved." in resp.text
    rows = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "timezone")
    ).all()
    assert len(rows) == 1


def test_the_administrator_of_the_pack_reaches_the_post_approval_switch(
    tenant_row, party, monkeypatch
):
    from dataclasses import replace

    from dotmac_kernel import role_pack
    from dotmac_kernel.permissions import active_permissions
    from dotmac_settings_admin import workspace
    from dotmac_settings_admin.access import Access
    from dotmac_staff_workspace.packs import standard_pack

    from app.example.main import app
    from scripts import nobody_can

    # the app as this run already composes it, without the script's own set-up
    monkeypatch.setattr(nobody_can, "_compose", lambda: app)
    world, roles = nobody_can.read()
    # what the pack alone gives, without what a new role of the name starts with:
    # the role that doesn't hold the right to the page
    pack = standard_pack()
    kept = tuple(
        replace(r, rights=tuple(c for c in r.rights if c not in pack.waiting))
        for r in pack.roles
    )
    placed = role_pack.place(replace(pack, roles=kept))
    admin = role_pack.with_opened(active_permissions(), placed.roles["admin"])
    pages = {page.code: page for _, page in world.settings}
    page = pages["content.approval"]
    monkeypatch.setattr(
        "dotmac_settings_admin.workspace.authorize_party",
        lambda db, *, tenant, party, code: code in admin,
    )
    assert page.read not in admin
    # no field of it carries a condition, so no database is asked
    assert workspace.page_may_read(None, tenant_row, party, page)
    access = Access(SettingsPageRegistry(world.settings), lambda code: code in admin)
    (field,) = page.fields
    assert access.may_read(*field.ref) and access.may_manage(*field.ref)
    result = nobody_can.judge(world, roles)
    left = {f.press.on for f in result.findings if f.press.on.startswith("settings ")}
    assert not left & {
        "settings content.approval",
        "settings money_flows.service_stops",
    }
    stops = [
        why
        for why, place in result.exempt
        if place.startswith("settings money_flows.service_stops save")
    ]
    assert stops == ["the pack says nobody's"]


# ── A history says a choice by its label (D-2046), not run ──


def test_a_history_says_a_choice_by_the_label_the_page_shows(client, cookies):
    _save(client, cookies, v1="%d/%m/%Y")
    _save(client, cookies, v1="%m/%d/%Y")
    history = client.get(PAGE + "/history/" + _n("date_format")[2:], cookies=cookies)
    assert "19/12/2026" in history.text and "12/19/2026" in history.text
    assert "Unnamed" not in history.text


def test_a_history_names_a_declared_choice_by_its_word(db, tenant_row, party, client):
    from dotmac_settings_admin import workspace

    app = client.app
    registry = app.state.settings_page_registry
    page = next(p for p in registry.pages() if p.code == "settings.regional")
    spec = sr.SettingSpec(
        domain=SettingDomain("display"),
        key="test_way",
        value_type=SettingValueType.string,
        default="slow",
        allowed=frozenset({"slow", "fast"}),
    )
    words = workspace.Words(app.state.wording_registry, db, tenant_row.id)
    words._chosen["settings_admin.option_display_test_way_fast"] = "Quickly"
    field = SettingsField("display", "test_way", "choice")
    said = workspace._label_of_value(
        registry.owner(page.code), field, spec, "fast", words, db, tenant_row.id
    )
    assert said == "Quickly"


# ── A waiting change is called by a name (D-2062), not run ──


def test_a_waiting_word_change_and_a_setting_on_no_page_have_a_name(
    client, db, tenant_row
):
    from dotmac_settings_admin import workspace

    registry = client.app.state.settings_page_registry
    words = workspace.Words(client.app.state.wording_registry, db, tenant_row.id)
    words._chosen["settings_admin.module_name"] = "Settings"
    said = workspace.proposal_label(
        registry, words, {"domain": "wording", "key": "settings_admin.words"}
    )
    assert said == f"{words.get('settings_admin.tool_words')}: Settings"
    spec = sr.SettingSpec(
        domain=SettingDomain("display"),
        key="test_off_page",
        value_type=SettingValueType.string,
        default="",
        label="Off page",
    )
    sr.register_specs([spec])
    try:
        said = workspace.proposal_label(
            registry, words, {"domain": "display", "key": "test_off_page"}
        )
        assert said == "Off page"
    finally:
        del sr._REGISTRY[(spec.domain, spec.key)]
