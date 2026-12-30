"""The report screens through the real surface mount, cookie sign-in and CSRF, as
the online database role. Authorization is stubbed at `authorize_party`."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_durable_timers.manifest import module as timers
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files
from dotmac_kernel import audit_actions, setting_domains, source_applications
from dotmac_kernel import contributions as contribution_state
from dotmac_kernel.capabilities import CapabilityCatalogue, install_capabilities
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    SourceColumn,
    SourceFilter,
    Viewer,
)
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRFMiddleware
from dotmac_kernel.models import AuthSession, Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.security import hash_token, issue_access_token
from dotmac_kernel.status_vocabulary import StatusVocabularyRegistry
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_runtime import mount_web_surfaces
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
    WebRouteRef,
    WebSurfaceRegistry,
)
from dotmac_reporting.exports import ExportPorts, install_export_ports
from dotmac_reporting.figures import (
    REPORTS_POINT,
    SHARE,
    ReportDefinition,
    ReportShape,
    Total,
    forget_removed_owners,
    save_view,
    saved_views,
)
from dotmac_reporting.manifest import module as reporting
from dotmac_reporting.web import template_dir
from dotmac_staff_workspace.signin.web import router as auth_web_router
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.test_durable_timers_isolation import _make_tenant, _tenant_session
from tests.test_reporting_export_task_pg import (
    snapshot_of,
    urls,  # noqa: F401 - fixture
)

EVERYTHING = frozenset(
    {
        "web.portal.staff.access",
        "reporting.reports.read",
        "reporting.periods.close",
        "reporting.views.share",
        "reporting.exports.administer",
        "orders.read",
        "orders.all",
        "orders.export",
    }
)


class Reader:
    def __init__(self) -> None:
        self.rows = [
            {"area": "north", "amount": Decimal("10.50"), "day": date(2026, 1, 5)},
            {"area": "south", "amount": Decimal("4"), "day": date(2026, 1, 9)},
        ]

    def _seen(self, query):
        area = query.filters.get("area")
        return [
            row
            for row in self.rows
            if (area is None or row["area"] == area)
            and (
                query.period_start is None
                or query.period_start <= row["day"] <= query.period_end
            )
        ]

    def count(self, db, scope, query) -> int:
        return len(self._seen(query))

    def page(self, db, scope, query) -> DatasetPage:
        return DatasetPage([{**row, "currency": "NGN"} for row in self._seen(query)])


class _Events:
    def emit(self, db, scope, event) -> None:
        pass


@pytest.fixture
def world(kept_catalogues: None, urls, monkeypatch, tmp_path):  # noqa: F811
    admin_url, app_url = urls
    reader = Reader()
    orders = ModuleManifest(
        code="orders",
        version="1.0.0",
        dependencies=("reporting",),
        permissions=(
            PermissionSpec("orders.read"),
            PermissionSpec("orders.all"),
            PermissionSpec("orders.export"),
        ),
        datasets=(
            Dataset(
                "orders.book",
                "Orders",
                (
                    SourceColumn("area", label="Area", example="north"),
                    SourceColumn(
                        "amount", ColumnType.MONEY, "Amount", example=Decimal("1")
                    ),
                    SourceColumn("currency", label="Currency", example="NGN"),
                ),
                "orders.read",
                reader,
                (SourceFilter("area", reads=()),),
                dated=True,
                currencies={"amount": "currency"},
                sees_all="orders.all",
                export_permission="orders.export",
                key="area",
                order=("area",),
            ),
        ),
        contributions=(
            Contribution(
                REPORTS_POINT,
                ReportDefinition(
                    "orders.by_area",
                    "Orders by area",
                    ReportShape("orders.book", {}, ("area",), (Total("amount"),)),
                ),
            ),
        ),
    )
    manifests = (
        ModuleManifest(
            code="portal_access",
            version="1",
            permissions=(PermissionSpec("web.portal.staff.access"),),
        ),
        ModuleManifest(
            code="auth", version="1", contract_version=1, web_routers=(auth_web_router,)
        ),
        files,
        timers,
        reporting,
        orders,
    )
    monkeypatch.setattr(contribution_state, "_active", None)
    install_contributions(ContributionRegistry(manifests))
    for state, registry in (
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(
            state, "_active_registry", registry.from_manifests(manifests)
        )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    install_export_ports(
        ExportPorts(
            LocalDiskStorageProvider(tmp_path),
            events=_Events(),
            snapshot=lambda tenant: snapshot_of(app_url, tenant),
        )
    )
    held = set(EVERYTHING)

    def holds(*_args, code: str, **_kwargs) -> bool:
        return code in held

    for name in ("deps", "web_runtime"):
        monkeypatch.setattr(f"dotmac_kernel.{name}.authorize_party", holds)
    monkeypatch.setattr("dotmac_reporting.access.authorize_party", holds)

    tenant_id = _make_tenant(admin_url)
    with _tenant_session(app_url, tenant_id) as db:
        tenant = db.get(Tenant, tenant_id)
        party = Party(
            tenant_id=tenant_id,
            party_type=PartyType.person,
            display_name="Reader One",
            email="reader@example.test",
        )
        db.add(party)
        db.flush()
        db.add(PartyPerson(party_id=party.id, first_name="R", last_name="O"))
        token, expires = issue_access_token(party.id, tenant_id)
        db.add(
            AuthSession(
                tenant_id=tenant_id,
                party_id=party.id,
                token_hash=hash_token(token),
                expires_at=expires,
            )
        )
        person = party.id
        db.commit()
        db.refresh(tenant)
        db.expunge(tenant)

    app = FastAPI()
    app.state.status_vocabulary_registry = StatusVocabularyRegistry.from_manifests(
        manifests
    )
    register_error_handlers(app)
    app.add_middleware(CSRFMiddleware, enabled=True, secret="screens-test-not-a-secret")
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
                    WebRouteRef("auth", "legacy", "login_page"),
                    WebRouteRef("auth", "legacy", "login_submit"),
                    WebRouteRef("auth", "legacy", "logout"),
                ),
                login_route=WebRouteRef("auth", "legacy", "login_page"),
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
        namespaced_dirs={"reporting": template_dir()},
    )
    mount_web_surfaces(
        app, registry=registry, enabled_modules=frozenset(m.code for m in manifests)
    )

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant
        return await call_next(request)

    def _session():
        with _tenant_session(app_url, tenant_id) as session:
            yield session
            session.commit()

    app.dependency_overrides[get_db] = _session
    client = TestClient(app, cookies={"access_token": token})
    yield {
        "client": client,
        "held": held,
        "reader": reader,
        "url": app_url,
        "tenant": tenant_id,
        "person": person,
    }
    install_export_ports(None)


ROOT = "/admin/reports"
BY_AREA = f"{ROOT}/report?ref=report:orders.by_area"
JANUARY = {"from": "2026-01-01", "to": "2026-01-31"}


def _get(world, path, status=200) -> str:
    response = world["client"].get(path)
    assert response.status_code == status, response.text
    return response.text


def _post(world, path, **data):
    page = _get(world, BY_AREA)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    return world["client"].post(
        f"{ROOT}{path}",
        data={"csrf_token": token, **data},
        follow_redirects=False,
    )


def _download(world, link):
    token = re.search(r'name="csrf_token" value="([^"]+)"', _get(world, BY_AREA))
    return world["client"].post(link, data={"csrf_token": token.group(1)})


def test_list_report_filters_grouping_and_totals(world) -> None:
    listing = _get(world, ROOT)
    assert "Orders by area" in listing and "No closed periods" in listing
    page = _get(world, BY_AREA)
    assert "10.50" in page and "south" in page and "Sum of amount" in page
    assert 'data-list-part="figures"' in page and 'data-list-part="commands"' in page
    assert "data-list-form" in page  # without it the refresh script ignores the form
    narrowed = _get(world, f"{BY_AREA}&shaped=1&f.area=south&g1=area&t1=max:amount")
    assert "Highest amount" in narrowed and "10.50" not in narrowed
    assert "is not a number column" in _get(world, f"{BY_AREA}&shaped=1&t1=sum:area")
    assert "Give both dates" in _get(world, f"{BY_AREA}&from=2026-01-01")


def test_empty_and_no_access_states(world) -> None:
    world["reader"].rows.clear()
    assert "No records" in _get(world, BY_AREA)
    assert "not available" in _get(world, f"{ROOT}/report?ref=report:nope.x", 404)
    world["held"].discard("orders.read")
    assert "No reports" in _get(world, ROOT)
    assert "not available" in _get(world, BY_AREA, 404)
    world["held"].discard("reporting.reports.read")
    assert world["client"].get(ROOT).status_code == 403


def test_save_share_and_delete_a_view(world) -> None:
    saved = _post(
        world,
        "/views",
        ref="report:orders.by_area",
        shaped="1",
        g1="area",
        name="Mine",
    )
    assert saved.status_code == 303, saved.text
    ref = re.search(r"ref=view%3A([0-9a-f-]+)", saved.headers["location"]).group(1)
    page = _get(world, f"{ROOT}/report?ref=view:{ref}")
    assert "Mine" in page and "Delete view" in page
    assert "Mine" in _get(world, ROOT)
    assert _post(world, "/views/delete", ref=f"view:{ref}").status_code == 303
    assert "Mine" not in _get(world, ROOT)


def test_export_has_a_state_a_download_and_a_history(world) -> None:
    done = _post(world, "/export", ref="report:orders.by_area", format="csv")
    assert done.status_code == 303, done.text
    past = _get(world, f"{ROOT}/exports")
    assert "Ready" in past and "Reader One" in past
    link = re.search(rf'action="({ROOT}/exports/[0-9a-f-]+)"', past).group(1)
    file = _download(world, link)
    assert file.status_code == 200 and "north" in file.text
    assert file.headers["content-disposition"].startswith("attachment")
    assert "Ready" in _get(world, BY_AREA)
    dated = _post(
        world, "/export", ref="report:orders.by_area", format="csv", **JANUARY
    )
    assert dated.status_code == 303, dated.text
    one_day = {"from": "2026-01-05", "to": "2026-01-05"}
    _post(world, "/export", ref="data:orders.book", format="csv", **one_day)
    newest = re.search(
        rf'action="({ROOT}/exports/[0-9a-f-]+)"', _get(world, f"{ROOT}/exports")
    ).group(1)
    cut = _download(world, newest).text
    assert "north" in cut and "south" not in cut
    world["held"].discard("reporting.exports.administer")
    assert "Reader One" not in _get(world, f"{ROOT}/exports")


def test_close_a_period_once_and_read_the_stored_figures(world) -> None:
    command = {"ref": "report:orders.by_area", **JANUARY}
    refused = _post(world, "/close", **command)
    assert refused.status_code == 200 and "Tick the box" in refused.text
    world["held"].discard("reporting.periods.close")
    assert "may not close" in _post(world, "/close", confirmed="true", **command).text
    world["held"].add("reporting.periods.close")
    done = _post(world, "/close", confirmed="true", **command)
    assert done.status_code == 303, done.text
    world["reader"].rows.clear()
    closed = _get(world, done.headers["location"])
    assert "10.50" in closed and "Closed" in closed
    assert "Orders by area" in _get(world, ROOT)


def test_a_form_without_a_csrf_token_is_refused(world) -> None:
    response = world["client"].post(f"{ROOT}/views", data={"name": "x"})
    assert response.status_code == 403


def test_views_of_a_removed_account_go_unless_shared(world) -> None:
    with _tenant_session(world["url"], world["tenant"]) as db:
        leaver = Party(
            tenant_id=world["tenant"],
            party_type=PartyType.person,
            display_name="Leaver",
        )
        db.add(leaver)
        db.commit()
        gone = Viewer(leaver.id, lambda _code: True, "staff")
    kept = Viewer(world["person"], lambda _code: True, "staff")
    with _tenant_session(world["url"], world["tenant"]) as db:
        from dotmac_kernel.cache import TenantScope
        from dotmac_reporting.models import SavedView

        scope = TenantScope(world["tenant"])
        for viewer, name, shared in (
            (gone, "gone", False),
            (gone, "gone but shared", True),
            (kept, "present", False),
        ):
            save_view(
                db,
                scope=scope,
                viewer=viewer,
                name=name,
                shape=ReportShape("orders.book"),
                shared=shared,
            )
        # switched off for a while: not gone
        db.get(Party, gone.person_id).is_active = False
        db.flush()
        waits = {v.name for v in saved_views(db, scope=scope, viewer=kept)}
        assert "gone" not in waits
        db.delete(db.get(Party, gone.person_id))
        db.flush()
        forget_removed_owners(db, scope=scope, now=datetime.now(UTC))
        # nothing saved is lost with the person who saved it
        assert sorted(db.scalars(select(SavedView.name))) == [
            "gone",
            "gone but shared",
            "present",
        ]
        left = {v.name: v.left for v in saved_views(db, scope=scope, viewer=kept)}
        assert left == {"gone": True, "gone but shared": True, "present": False}
        plain = Viewer(kept.person_id, lambda code: code != SHARE, "staff")
        names = [v.name for v in saved_views(db, scope=scope, viewer=plain)]
        assert "gone" not in names
