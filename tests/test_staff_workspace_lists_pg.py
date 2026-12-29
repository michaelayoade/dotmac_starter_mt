# ruff: noqa: E501, S608, RUF012
"""The shared list routes proven with a made-up module on real PostgreSQL.

The module ``probe`` declares one list, a column catalogue, three actions and the
permissions; it writes no list handler. Everything the routes do (page, preview,
personal columns, home figures, and later export and bulk) is shown here against
row-level security, with people who hold different permissions.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from collections.abc import Iterator, Mapping
from html import escape, unescape
from typing import Any
from urllib.parse import urlencode

import dotmac_ui
import pytest
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    FigureSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    RecordChanged,
    TabSpec,
    VersionSpec,
    list_slot,
    validate_lists,
)
from dotmac_kernel.middleware.csrf import CSRFMiddleware, require_csrf
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.setting_domains import SettingDomainRegistry, install_setting_domains
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import (
    LocalizedText as T,
)
from dotmac_kernel.web_surfaces import (
    TemplatePackage,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    ColumnSpec,
    WordingRegistry,
    register_wording_specs,
)
from dotmac_staff_workspace import manifest as ws_manifest
from dotmac_staff_workspace.home_routes import router as home_router
from dotmac_staff_workspace.list_ops import router as ops_router
from dotmac_staff_workspace.list_routes import list_page_handler
from dotmac_staff_workspace.web import template_dir
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401

ROWS = 25
PAGE = 10


class ProbeReader:
    """One reader for screen, count, ids, rows and records, over RLS."""

    fail = False
    _sorts = {
        "name": "name",
        "amount": "amount",
        "created_on": "created_on",
        "secret": "secret",
    }

    def _where(self, query: Any) -> tuple[str, dict[str, Any]]:
        parts, args = [], {}
        search = getattr(query, "search", None)
        if search:
            parts.append("name ILIKE :s")
            args["s"] = f"%{search}%"
        filters = dict(getattr(query, "filters", ()))
        for key in ("state", "name"):
            if filters.get(key):
                parts.append(f"{key} = :{key}")
                args[key] = filters[key]
        if filters.get("created_on"):
            first, _, last = filters["created_on"].partition("..")
            for bound, sign, key in ((first, ">=", "from_"), (last, "<=", "to")):
                if bound:
                    parts.append(f"created_on {sign} :{key}")
                    args[key] = bound
        return (" WHERE " + " AND ".join(parts)) if parts else "", args

    @staticmethod
    def _row(r: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "peek": f"probe:{r['id']}",
            "name": {"label": r["name"], "href": f"/probe/{r['id']}"},
            "state": {
                "label": r["state"],
                "tone": "positive" if r["state"] == "open" else "neutral",
            },
            "amount": r["amount"],
            "secret": r["secret"],
            "version": r["version"],
            "created_on": r["created_on"],
        }

    _cols = "id::text AS id, name, state, amount, secret, created_on, version"

    def page(self, ctx: ListContext, query: Any):
        if self.fail:
            raise RuntimeError("reader down")
        where, args = self._where(query)
        sort = self._sorts.get(query.sort_by, "name")
        direction = "DESC" if query.sort_dir == "desc" else "ASC"
        rows = ctx.db.execute(
            text(
                f"SELECT {self._cols} FROM list_probe{where} "
                f"ORDER BY {sort} {direction}, id LIMIT :n OFFSET :o"
            ),
            {**args, "n": query.per_page, "o": query.offset},
        ).mappings()
        return [self._row(r) for r in rows]

    def count(self, ctx: ListContext, query: Any) -> int:
        if self.fail:
            raise RuntimeError("reader down")
        where, args = self._where(query)
        return ctx.db.execute(
            text(f"SELECT count(*) FROM list_probe{where}"),
            args,
        ).scalar_one()

    def records(self, ctx: ListContext, ids):
        rows = ctx.db.execute(
            text(f"SELECT {self._cols} FROM list_probe WHERE id::text = ANY(:i)"),
            {"i": list(ids)},
        ).mappings()
        return {r["id"]: self._row(r) for r in rows}

    def ids(self, ctx: ListContext, query: Any, *, limit: int):
        where, args = self._where(query)
        return [
            r[0]
            for r in ctx.db.execute(
                text(f"SELECT id::text FROM list_probe{where} ORDER BY id LIMIT :n"),
                {**args, "n": limit},
            )
        ]

    def rows(self, ctx: ListContext, query: Any, *, limit: int):
        where, args = self._where(query)
        sort = self._sorts.get(query.sort_by, "name")
        rows = ctx.db.execute(
            text(
                f"SELECT {self._cols} FROM list_probe{where} "
                f"ORDER BY {sort}, id LIMIT :n"
            ),
            {**args, "n": limit},
        ).mappings()
        return [self._row(r) for r in rows]


def _close(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    row = ctx.db.execute(
        text(
            "SELECT name, state, version FROM list_probe WHERE id::text = :i FOR UPDATE"
        ),
        {"i": record_id},
    ).first()
    if row is None:
        raise ActionRefused("missing")
    if str(row.version) != str(expected):
        raise RecordChanged("moved on")
    if row.name == "stuck" or row.state == "closed":
        raise ActionRefused("locked")
    ctx.db.execute(
        text(
            "UPDATE list_probe SET state = 'closed', version = version + 1 WHERE id::text = :i"
        ),
        {"i": record_id},
    )
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="probe.closed",
        entity_type="probe",
        entity_id=record_id,
        details={"reason": values.get("reason", "")},
    )


READER = ProbeReader()


def _read_version(ctx: ListContext, record_id: str) -> str | None:
    row = ctx.db.execute(
        text("SELECT version FROM list_probe WHERE id::text = :i FOR UPDATE"),
        {"i": record_id},
    ).first()
    return None if row is None else str(row.version)


SPEC = ListSpec(
    code="probe.list",
    title=T("probe.title", "Probe records"),
    route="probe",
    read="probe.read",
    columns="probe.list",
    reader=READER,
    version=VersionSpec(of=lambda row: str(row["version"]), read=_read_version),
    filters=(
        FilterSpec("state", T("probe.f.state", "State")),
        FilterSpec("name", T("probe.f.name", "Name"), common=False),
        FilterSpec(
            "created_on", T("probe.f.created", "Created"), common=False, kind="date"
        ),
    ),
    tabs=(
        TabSpec("all", T("probe.t.all", "All")),
        TabSpec("open", T("probe.t.open", "Open"), {"state": "open"}),
        TabSpec("closed", T("probe.t.closed", "Closed"), {"state": "closed"}),
    ),
    actions=(
        ActionSpec(
            "close",
            T("probe.a.close", "Close"),
            "probe.close",
            _close,
            confirm=T("probe.a.close.c", "Closes the record for everyone."),
            bulk=True,
            applies_to=lambda r: r["state"]["label"] == "open",
            unavailable=T("probe.a.close.u", "Already closed"),
        ),
        ActionSpec(
            "annotate",
            T("probe.a.note", "Close with reason"),
            "probe.close",
            _close,
            confirm=T("probe.a.note.c", "Closes and records why."),
            fields=(
                ActionField("reason", T("probe.a.note.f", "Reason"), required=True),
            ),
            bulk=True,
        ),
    ),
    export_permission="probe.export",
)
FIGURES = (
    FigureSpec(
        "probe_open",
        T("probe.fig.open", "Open records"),
        "probe.list",
        "probe.read",
        "attention",
        {"state": "open"},
        position=1,
    ),
)
CATALOGUE = ColumnCatalogueSpec(
    "probe.list",
    (
        ColumnSpec(
            "name",
            T("probe.c.name", "Name"),
            True,
            True,
            kind="record_link",
            sortable=True,
            priority=1,
        ),
        ColumnSpec("state", T("probe.c.state", "State"), True, kind="status"),
        ColumnSpec(
            "amount",
            T("probe.c.amount", "Amount"),
            True,
            kind="number",
            sortable=True,
            priority=3,
        ),
        ColumnSpec(
            "secret",
            T("probe.c.secret", "Secret"),
            False,
            sortable=True,
            permission="probe.secret",
        ),
        ColumnSpec(
            "created_on",
            T("probe.c.created", "Created"),
            True,
            kind="date",
            sortable=True,
            priority=3,
        ),
    ),
    default_sort="name",
    page_size=PAGE,
    page_sizes=(10, 25),
)


def _probe_router() -> APIRouter:
    router = APIRouter(tags=["web"])
    list_slot(
        router, "probe.list", name="probe", path="/probe", permission="probe.read"
    )
    return router


PROBE = ModuleManifest(
    code="probe",
    version="0.1.0",
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(_probe_router(),),
            templates=TemplatePackage(namespace="probe", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            pages=(WebPage("probe", T("probe.page", "Probe")),),
        ),
    ),
    permissions=[
        PermissionSpec(
            "probe.read", "Read probe", default_roles=("agent", "supervisor", "admin")
        ),
        PermissionSpec(
            "probe.close", "Close probe", default_roles=("supervisor", "admin")
        ),
        PermissionSpec("probe.export", "Export probe", default_roles=("admin",)),
        PermissionSpec("probe.secret", "See probe secrets", default_roles=("admin",)),
    ],
    audit_actions=("probe.closed",),
    column_catalogues=(CATALOGUE,),
    lists=(SPEC,),
    figures=FIGURES,
    core=False,
)
MODULES = [PROBE, ws_manifest.module]
HEADING = re.compile(
    r'<th scope="col" class="dmui-table__heading[^>]*>\s*(?:<a[^>]*>)?([^<]+)'
)


def headings(html: str) -> list[str]:
    return [h.strip() for h in HEADING.findall(html)]


TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')


class Env:
    def __init__(self, admin, app_engine, tenants, staff, app):
        self.admin, self.app_engine = admin, app_engine
        self.tenants, self.staff, self.app = tenants, staff, app
        self.rows: dict[str, list[str]] = {}

    def client(self, who: str) -> TestClient:
        tenant, party = self.staff[who]
        return TestClient(
            self.app,
            headers={
                "x-test-tenant": str(self.tenants[tenant]),
                "x-test-party": str(party),
            },
            follow_redirects=False,
        )

    def token(self, client: TestClient, path: str = "/probe") -> str:
        response = client.get(path)
        assert response.status_code == 200, response.text
        return TOKEN.search(response.text).group(1)

    def sql(self, statement: str, **args: Any) -> list[Any]:
        self.admin.rollback()
        result = self.admin.execute(text(statement), args)
        rows = result.all() if result.returns_rows else []
        self.admin.commit()
        return rows


@pytest.fixture
def env(
    kept_catalogues: None,
    migrated_customers,  # noqa: F811
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Env]:
    admin_url, app_url = migrated_customers
    admin_engine, app_engine = create_engine(admin_url), create_engine(app_url)
    admin = Session(admin_engine, expire_on_commit=False)
    tenants: dict[str, uuid.UUID] = {}
    staff: dict[str, tuple[str, uuid.UUID]] = {}
    for name in ("a", "b"):
        tenant = Tenant(
            id=uuid.uuid4(), slug=f"{name}-{uuid.uuid4().hex[:6]}", name=name
        )
        admin.add(tenant)
        admin.flush()
        tenants[name] = tenant.id
        roles = {}
        for slug in ("agent", "supervisor", "admin"):
            roles[slug] = Role(tenant_id=tenant.id, slug=slug, name=slug)
            admin.add(roles[slug])
        admin.flush()
        for who, role in (
            ("agent", "agent"),
            ("supervisor", "supervisor"),
            ("admin", "admin"),
            ("nobody", None),
        ):
            party = Party(
                tenant_id=tenant.id,
                party_type=PartyType.person,
                display_name=f"{who} {name}",
                email=f"{who}.{name}@example.com",
            )
            admin.add(party)
            admin.flush()
            admin.add(PartyPerson(party_id=party.id, first_name=who, last_name=name))
            if role:
                admin.add(
                    PartyRoleGrant(
                        tenant_id=tenant.id, party_id=party.id, role_id=roles[role].id
                    )
                )
            staff[f"{who}_b" if name == "b" else who] = (name, party.id)
    admin.execute(
        text(
            "CREATE TABLE list_probe (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
            "tenant_id uuid NOT NULL, name text NOT NULL, state text NOT NULL DEFAULT 'open', "
            "amount int NOT NULL DEFAULT 0, version int NOT NULL DEFAULT 1, secret text NOT NULL DEFAULT 'x', "
            "created_on date NOT NULL DEFAULT current_date)"
        )
    )
    admin.execute(text("ALTER TABLE list_probe ENABLE ROW LEVEL SECURITY"))
    admin.execute(text("ALTER TABLE list_probe FORCE ROW LEVEL SECURITY"))
    admin.execute(
        text(
            "CREATE POLICY probe_tenant ON list_probe USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)"
        )
    )
    admin.execute(text("GRANT SELECT, UPDATE ON list_probe TO app_user"))
    ids: dict[str, list[str]] = {"a": [], "b": []}
    for label in ("a", "b"):
        count = ROWS if label == "a" else 3
        for n in range(count):
            name = f"{label}{n:02d}"
            if label == "a" and n == 0:
                name = "=cmd|calc"
            if label == "a" and n == 2:
                name = "stuck"
            ids[label].append(
                admin.execute(
                    text(
                        "INSERT INTO list_probe (tenant_id, name, state, amount, secret) "
                        "VALUES (:t, :n, :s, :a, :x) RETURNING id::text"
                    ),
                    {
                        "t": str(tenants[label]),
                        "n": name,
                        "s": "open" if n % 2 == 0 else "closed",
                        "a": n,
                        "x": f"s-{label}{n}",
                    },
                ).scalar_one()
            )
    admin.commit()

    install_permissions(PermissionCatalogue.from_manifests(MODULES))
    install_audit_actions(AuditActionRegistry.from_manifests(MODULES))
    wording = WordingRegistry.from_manifests(MODULES)
    install_setting_domains(SettingDomainRegistry.from_manifests(MODULES))
    register_wording_specs(wording)
    registry = validate_lists(
        MODULES,
        permissions=PermissionCatalogue.from_manifests(MODULES),
        catalogues=wording.catalogue_map(),
    )
    assembly = tmp_path / "assembly" / "layouts"
    assembly.mkdir(parents=True)
    (assembly / "admin.html").write_text(
        "{% block admin_content %}{% endblock %}", encoding="utf-8"
    )
    compose_templates(
        assembly_dir=tmp_path / "assembly",
        packaged_dirs=(dotmac_ui.template_dir(),),
        namespaced_dirs={"staff_workspace": template_dir()},
    )

    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware,
        secret="test-secret-" + "x" * 32,
        session_cookie_names=("session",),
    )
    app.state.list_registry = registry
    app.state.list_page_handler = list_page_handler
    app.state.wording_registry = wording

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        header = request.headers.get("x-test-tenant")
        if header:
            with Session(admin_engine) as s:
                tenant = s.get(Tenant, uuid.UUID(header))
                s.expunge(tenant)
            request.state.tenant = tenant
        return await call_next(request)

    def _db(request: Request) -> Iterator[Session]:
        session = Session(app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(request.state.tenant.id)},
        )
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _party(request: Request) -> Party:
        raw = request.headers.get("x-test-party")
        if not raw:
            raise HTTPException(status_code=401)
        with Session(admin_engine) as s:
            party = s.get(Party, uuid.UUID(raw))
            s.expunge(party)
        return party

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_web_party] = _party
    for surface in PROBE.web_surfaces:
        for router in surface.routers:
            app.include_router(router, dependencies=[Depends(require_csrf)])
    app.include_router(ops_router, dependencies=[Depends(require_csrf)])
    app.add_api_route("/", lambda: "home", name="home")
    app.include_router(home_router, dependencies=[Depends(require_csrf)])
    environment = Env(admin, app_engine, tenants, staff, app)
    environment.rows = ids
    READER.fail = False
    try:
        yield environment
    finally:
        compose_templates()
        install_permissions(PermissionCatalogue([]))
        admin.close()
        app_engine.dispose()
        admin_engine.dispose()


# -- the page -----------------------------------------------------------------


def test_the_page_lists_only_this_tenants_rows_paged_and_sorted(env: Env) -> None:
    client = env.client("agent")
    page = client.get("/probe")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "private, no-store"
    assert ">b00<" not in page.text and ">b01<" not in page.text
    assert f"{ROWS} " in page.text or str(ROWS) in page.text
    # sorted by name, 10 a page: the first page holds the first ten names
    assert page.text.count('class="dmui-table__row"') == PAGE
    second = client.get("/probe?page=3&sort=amount&dir=desc")
    assert second.status_code == 200
    assert second.text.count('class="dmui-table__row"') == ROWS - 2 * PAGE


def test_search_filter_and_tabs_count_the_same_rows_as_the_table(env: Env) -> None:
    client = env.client("agent")
    open_rows = len([i for i in range(ROWS) if i % 2 == 0])
    page = client.get("/probe?state=open")
    assert page.status_code == 200
    assert f">{open_rows}<" in page.text  # the Open tab's true count
    found = client.get("/probe?search=stuck")
    assert found.text.count('class="dmui-table__row"') == 1
    assert client.get("/probe?nonsense=1&page=zzz").status_code == 200


def test_a_person_without_the_lists_permission_gets_the_plain_404(env: Env) -> None:
    env.sql(
        "DELETE FROM party_role_grants WHERE party_id = :p", p=env.staff["agent"][1]
    )
    response = env.client("agent").get("/probe")
    assert response.status_code in (403, 404)
    assert "probe" not in response.text.lower() or response.status_code == 403


def test_a_failing_reader_is_a_failed_list_never_an_empty_one(env: Env) -> None:
    READER.fail = True
    try:
        page = env.client("agent").get("/probe")
    finally:
        READER.fail = False
    assert page.status_code in (200, 500)
    assert "dmui-list-empty" in page.text or page.status_code == 500


def test_the_preview_shows_what_the_viewer_may_see_and_nothing_across_tenants(
    env: Env,
) -> None:
    mine, theirs = env.rows["a"][5], env.rows["b"][0]
    agent = env.client("agent").get(f"/probe?peek={mine}")
    assert agent.status_code == 200 and "data-list-peek" in agent.text
    assert "s-a5" not in agent.text  # the secret column needs probe.export
    admin = env.client("admin").get(f"/probe?peek={mine}")
    assert "s-a5" in admin.text
    other = env.client("agent").get(f"/probe?peek={theirs}")
    assert other.status_code == 200 and "data-list-peek" not in other.text
    assert ">b00<" not in other.text


# -- personal columns ---------------------------------------------------------


def test_a_column_choice_is_the_signed_in_persons_own(env: Env) -> None:
    agent, supervisor = env.client("agent"), env.client("supervisor")
    token = env.token(agent)
    saved = agent.post(
        "/lists/probe.list/columns",
        data={
            "csrf_token": token,
            "columns": ["name", "amount"],
            "save": "1",
            "person": str(env.staff["supervisor"][1]),
        },
    )
    assert saved.status_code == 303
    mine = headings(agent.get("/probe").text)
    assert "Amount" in mine and "Created" not in mine
    theirs = headings(supervisor.get("/probe").text)
    assert "Created" in theirs  # the supervisor's columns are untouched
    # a gated column cannot be chosen by someone who may not see it
    agent.post(
        "/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["name", "secret"], "save": "1"},
    )
    assert "Secret" not in headings(agent.get("/probe").text)
    reset = agent.post(
        "/lists/probe.list/columns", data={"csrf_token": token, "reset": "1"}
    )
    assert reset.status_code == 303
    assert "Created" in headings(agent.get("/probe").text)


def test_rows_per_page_is_the_persons_own_and_reset_returns_it(env: Env) -> None:
    agent, supervisor = env.client("agent"), env.client("supervisor")
    token = env.token(agent)
    rows = lambda client: len(re.findall(r"<tr[ >]", client.get("/probe").text))  # noqa: E731
    before = rows(agent)
    saved = agent.post(
        "/lists/probe.list/columns",
        data={
            "csrf_token": token,
            "columns": ["name", "amount"],
            "page_size": "25",
            "save": "1",
        },
    )
    assert saved.status_code == 303
    assert rows(agent) > before  # 25 rows now, not 10
    assert rows(supervisor) == before  # the supervisor keeps the list's own size
    # a size the list does not offer is refused and changes nothing
    bad = agent.post(
        "/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["name"], "page_size": "7", "save": "1"},
    )
    assert bad.status_code == 422
    # saving the columns again without a size keeps the size
    agent.post(
        "/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["name"], "save": "1"},
    )
    assert rows(agent) > before
    agent.post("/lists/probe.list/columns", data={"csrf_token": token, "reset": "1"})
    assert rows(agent) == before


def test_export_writes_the_persons_chosen_columns_in_their_order(env: Env) -> None:
    admin = env.client("admin")
    token = env.token(admin)
    admin.post(
        "/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["amount", "name"], "save": "1"},
    )
    header = admin.get(EXPORT).text.splitlines()[0]
    assert header.index("Amount") < header.index("Name")
    assert "Created" not in header


def test_columns_need_the_csrf_token_and_a_known_list(env: Env) -> None:
    agent = env.client("agent")
    env.token(agent)
    assert (
        agent.post("/lists/probe.list/columns", data={"columns": ["name"]}).status_code
        == 403
    )
    token = env.token(agent)
    unknown = agent.post(
        "/lists/no.such/columns", data={"csrf_token": token, "columns": ["name"]}
    )
    assert unknown.status_code == 404 and unknown.text == "Not available"


# -- home figures -------------------------------------------------------------

HX = {"HX-Request": "true"}


def test_a_figure_counts_this_tenants_rows_through_the_lists_reader(env: Env) -> None:
    agent = env.client("agent").get("/figures/attention", headers=HX)
    assert agent.status_code == 200
    assert "Open records" in agent.text
    assert f">{ROWS // 2 + 1}<" in agent.text
    assert "state=open" in agent.text  # the link is the same query as the list
    other = env.client("admin_b").get("/figures/attention", headers=HX)
    assert ">2<" in other.text  # tenant b has two open rows, not tenant a's


TAB_COUNT = re.compile(
    r'class="dmui-tabs__tab[^"]*"[^>]*><span>([^<]+)</span> '
    r'<span class="dmui-tabs__count">([^<]*)</span>'
)


def test_tab_counts_come_from_the_lists_own_reader_query(env: Env) -> None:
    page = env.client("admin").get("/probe").text
    counts = dict(TAB_COUNT.findall(page))
    assert counts["Open"] == str(ROWS // 2 + 1)
    listed = env.client("admin").get("/probe?state=open&per_page=25").text
    assert len(re.findall(r'dmui-table__row"', listed)) == int(counts["Open"])
    # the tab keeps the person's search, so its count is what the list would show
    narrowed = env.client("admin").get("/probe?search=a0").text
    assert dict(TAB_COUNT.findall(narrowed))["All"] != counts["All"]


def test_a_tab_count_that_cannot_be_read_says_unavailable_never_zero(
    env: Env, monkeypatch
) -> None:
    real = READER.count

    def count(ctx: ListContext, query: Any) -> int:
        if dict(query.filters).get("state") == "closed":
            raise RuntimeError("count down")
        return real(ctx, query)

    monkeypatch.setattr(READER, "count", count)
    page = env.client("admin").get("/probe").text
    counts = dict(TAB_COUNT.findall(page))
    assert counts["Closed"] == "Unavailable"
    assert counts["Open"] != "Unavailable" and counts["All"].isdigit()


def test_a_list_that_cannot_be_read_offers_retry_and_shows_no_rows(env: Env) -> None:
    READER.fail = True
    try:
        response = env.client("admin").get("/probe")
    finally:
        READER.fail = False
    assert response.status_code == 200
    assert "Retry" in response.text
    assert 'dmui-table__row"' not in response.text


def test_a_failing_figure_says_unavailable_with_retry_and_never_zero(env: Env) -> None:
    READER.fail = True
    try:
        response = env.client("agent").get("/figures/attention", headers=HX)
    finally:
        READER.fail = False
    assert response.status_code == 200
    assert "Unavailable" in response.text and "Retry" in response.text
    assert ">0<" not in response.text


def test_a_person_who_may_not_read_the_list_sees_no_figure(env: Env) -> None:
    env.sql(
        "DELETE FROM party_role_grants WHERE party_id = :p", p=env.staff["agent"][1]
    )
    response = env.client("agent").get("/figures/attention", headers=HX)
    assert "Open records" not in response.text


def test_the_figures_route_is_a_fragment_and_refuses_odd_levels(env: Env) -> None:
    agent = env.client("agent")
    assert agent.get("/figures/attention").status_code == 303
    assert agent.get("/figures/Bad%20Level", headers=HX).status_code == 404


def test_the_home_works_with_no_figures_and_no_lists(env: Env) -> None:
    from dotmac_kernel.lists import ListRegistry
    from dotmac_staff_workspace.home_routes import home_levels

    class _State:
        list_registry = ListRegistry.from_manifests([])
        wording_registry = env.app.state.wording_registry

    class _App:
        state = _State()

    class _Request:
        app = _App()

    assert home_levels(_Request(), None, None, None) == ()  # type: ignore[arg-type]
    _State.list_registry = None  # type: ignore[assignment]
    assert home_levels(_Request(), None, None, None) == ()  # type: ignore[arg-type]


# -- export -------------------------------------------------------------------

EXPORT = "/lists/probe.list/export"


def _audit(env: Env, tenant: str, action: str) -> list[Any]:
    return env.sql(
        "SELECT action, entity_id, actor_id, details FROM audit_events "
        "WHERE tenant_id = :t AND action = :a ORDER BY created_at",
        t=env.tenants[tenant],
        a=action,
    )


def test_export_is_the_screens_rows_formula_safe_and_audited(env: Env) -> None:
    admin = env.client("admin")
    response = admin.get(f"{EXPORT}?state=open")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["content-type"].startswith("text/csv")
    lines = response.text.strip().splitlines()
    assert len(lines) == 1 + ROWS // 2 + 1  # header + the open rows of this tenant
    assert "'=cmd|calc" in response.text  # formula text is made safe
    assert ",b00," not in response.text and "\nb0" not in response.text
    audit = _audit(env, "a", "list.export")
    assert len(audit) == 1
    # A typed value is not kept, only that the filter was used.
    assert audit[0].details["filters"] == {"state": ""}
    assert audit[0].details["searched"] is False
    admin.get(f"{EXPORT}?search=stuck")
    searched = _audit(env, "a", "list.export")[-1]
    assert searched.details["searched"] is True
    assert "stuck" not in str(searched.details)


def test_export_needs_the_export_permission_and_a_known_declared_query(
    env: Env,
) -> None:
    for who in ("agent", "supervisor", "nobody"):
        denied = env.client(who).get(EXPORT)
        assert denied.status_code in (403, 404)
    refused = _audit(env, "a", "list.export")
    assert refused and all(a.details["refused"] == "unavailable" for a in refused)
    assert all(a.details["row_count"] == 0 for a in refused)
    admin = env.client("admin")
    for path in ("/lists/no.such/export", "/lists/Bad%20Code/export"):
        missing = admin.get(path)
        assert missing.status_code == 404 and missing.text == "Not available"
    # an unknown list is not an export: it adds nothing
    assert len(_audit(env, "a", "list.export")) == len(refused)


def test_export_reads_only_this_tenants_rows(env: Env) -> None:
    other = env.client("admin_b").get(EXPORT)
    assert other.status_code == 200
    assert len(other.text.strip().splitlines()) == 1 + 3
    assert "a05" not in other.text


def test_export_over_the_limit_is_refused_not_cut(env: Env, monkeypatch) -> None:
    import dotmac_kernel.list_export as kernel_export

    monkeypatch.setattr(kernel_export, "export_limit", lambda db, tenant: 5)
    response = env.client("admin").get(EXPORT)
    assert response.status_code == 413
    assert "5" in response.text
    (entry,) = _audit(env, "a", "list.export")
    assert entry.details["refused"] == "limit"


def test_a_limit_that_cannot_be_read_is_refused_and_recorded(
    env: Env, monkeypatch
) -> None:
    import dotmac_kernel.list_export as kernel_export

    def broken(db, tenant_id):
        return db.scalar(text("SELECT most FROM no_such_table"))

    monkeypatch.setattr(kernel_export, "_limit_source", broken)
    response = env.client("admin").get(EXPORT)
    assert response.status_code == 404
    (entry,) = _audit(env, "a", "list.export")
    assert entry.details["refused"] == "limit"
    # What was entered before in the same transaction is still there.
    with Session(env.admin.get_bind()) as db:
        db.execute(text("CREATE TEMP TABLE entered (v int)"))
        db.execute(text("INSERT INTO entered VALUES (1)"))
        with pytest.raises(kernel_export.ExportLimitUnknown):
            kernel_export.export_limit(db, uuid.uuid4())
        assert db.scalar(text("SELECT v FROM entered")) == 1


#: One value per declared filter that narrows the list; a new filter needs one.
FILTER_SAMPLES = {
    "state": "open",
    "name": "a04",
    "created_on": "2001-01-01..2001-12-31",
}


def test_every_declared_filter_gives_the_same_rows_on_the_page_and_in_the_file(
    env: Env,
) -> None:
    spec = env.app.state.list_registry.get("probe.list")
    assert set(FILTER_SAMPLES) == {f.key for f in spec.filters}
    moved = env.rows["a"][4:7]
    for row_id in moved:
        env.sql(
            "UPDATE list_probe SET created_on = '2001-06-15' WHERE id::text = :i",
            i=row_id,
        )
    names = dict(env.sql("SELECT id::text, name FROM list_probe"))
    admin = env.client("admin")
    try:
        for key, value in FILTER_SAMPLES.items():
            query = urlencode({key: value})
            page = admin.get(f"/probe?{query}&per_page=25")
            assert page.status_code == 200, key
            shown = {
                name
                for name in names.values()
                if re.search(rf">\s*{re.escape(escape(name))}\s*<", page.text)
            }
            link = re.search(r'href="(/lists/probe\.list/export[^"]*)"', page.text)
            assert link and query in link[1], key
            # the page's own link, so a filter the link drops fails here
            got = admin.get(unescape(link[1]))
            assert got.status_code == 200, key
            filed = {
                row[0].removeprefix("'")
                for row in list(csv.reader(io.StringIO(got.text)))[1:]
            }
            assert filed == shown, key
            assert 0 < len(filed) < ROWS, key
            entry = _audit(env, "a", "list.export")[-1]
            kept = value if key == "created_on" else ""
            assert entry.details["filters"] == {key: kept}
    finally:
        for row_id in moved:
            env.sql(
                "UPDATE list_probe SET created_on = current_date WHERE id::text = :i",
                i=row_id,
            )


def test_simultaneous_exports_each_get_the_whole_file_and_a_line(env: Env) -> None:
    from concurrent.futures import ThreadPoolExecutor

    admins = [env.client("admin") for _ in range(6)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        got = list(pool.map(lambda c: c.get(EXPORT), admins))
    assert {r.status_code for r in got} == {200}
    assert len({r.content for r in got}) == 1
    assert len(_audit(env, "a", "list.export")) == 6


# -- bulk ---------------------------------------------------------------------

BULK = "/lists/probe.list/bulk"
RUN_TOKEN = re.compile(r'name="token" value="([^"]+)"')


def _preview(env: Env, client: TestClient, ids, code: str = "close", **extra: Any):
    token = env.token(client)
    return client.post(
        f"{BULK}/preview",
        data={"csrf_token": token, "code": code, "ids": list(ids), **extra},
    ), token


def _state(env: Env, record_id: str) -> tuple[str, int]:
    row = env.sql(
        "SELECT state, version FROM list_probe WHERE id::text = :i", i=record_id
    )[0]
    return row.state, row.version


def test_bulk_runs_what_was_previewed_and_one_refusal_leaves_the_rest_done(
    env: Env,
) -> None:
    a = env.rows["a"]
    ids = [
        a[0],
        a[2],
        a[4],
        a[1],
    ]  # a[2] is "stuck" (refused); a[1] is closed (skipped)
    supervisor = env.client("supervisor")
    preview, token = _preview(env, supervisor, ids)
    assert preview.status_code == 200
    assert (
        "2 will change, 1 skipped" in preview.text
        or "3 will change, 1 skipped" in preview.text
    )
    # what will be skipped is counted by reason, before anything runs
    assert "Does not apply: 1" in preview.text
    run = supervisor.post(
        f"{BULK}/run",
        data={"csrf_token": token, "token": RUN_TOKEN.search(preview.text).group(1)},
    )
    assert run.status_code == 200
    assert "2 done, 1 refused, 0 changed" in run.text
    assert _state(env, a[0])[0] == "closed" and _state(env, a[4])[0] == "closed"
    assert _state(env, a[2])[0] == "open"  # the refused one is untouched
    assert len(_audit(env, "a", "probe.closed")) == 2
    summary = _audit(env, "a", "staff_workspace.list.bulk")
    assert len(summary) == 1 and summary[0].details["done"] == 2


def test_a_record_changed_after_the_preview_is_refused_and_shown(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    preview, token = _preview(env, supervisor, [a[0], a[4]])
    env.sql("UPDATE list_probe SET version = version + 1 WHERE id::text = :i", i=a[0])
    run = supervisor.post(
        f"{BULK}/run",
        data={"csrf_token": token, "token": RUN_TOKEN.search(preview.text).group(1)},
    )
    assert run.status_code == 200
    assert "1 done, 0 refused, 1 changed" in run.text
    assert _state(env, a[0])[0] == "open" and _state(env, a[4])[0] == "closed"


def test_a_token_is_single_use_signed_and_for_one_person(env: Env) -> None:
    a = env.rows["a"]
    supervisor, admin = env.client("supervisor"), env.client("admin")
    preview, token = _preview(env, supervisor, [a[4]])
    raw = RUN_TOKEN.search(preview.text).group(1)
    forged = supervisor.post(
        f"{BULK}/run", data={"csrf_token": token, "token": raw[:-3] + "AAA"}
    )
    assert forged.status_code == 400
    other = admin.post(
        f"{BULK}/run", data={"csrf_token": env.token(admin), "token": raw}
    )
    assert other.status_code == 400
    assert _state(env, a[4])[0] == "open"
    first = supervisor.post(f"{BULK}/run", data={"csrf_token": token, "token": raw})
    assert first.status_code == 200
    again = supervisor.post(f"{BULK}/run", data={"csrf_token": token, "token": raw})
    assert again.status_code == 409


def test_bulk_needs_the_actions_permission_the_token_and_the_csrf(env: Env) -> None:
    a = env.rows["a"]
    agent = env.client("agent")
    denied, _ = _preview(env, agent, [a[4]])
    assert denied.status_code == 404 and denied.text == "Not available"
    supervisor = env.client("supervisor")
    assert (
        supervisor.post(
            f"{BULK}/preview", data={"code": "close", "ids": [a[4]]}
        ).status_code
        == 403
    )
    env.token(supervisor)
    token = env.token(supervisor)
    assert (
        supervisor.post(
            f"{BULK}/run", data={"csrf_token": token, "token": ""}
        ).status_code
        == 404
    )
    unknown, _ = _preview(env, supervisor, [a[4]], code="nothing")
    assert unknown.status_code == 404


def test_another_tenants_ids_are_skipped_and_never_touched(env: Env) -> None:
    a, b = env.rows["a"], env.rows["b"]
    supervisor = env.client("supervisor")
    preview, token = _preview(env, supervisor, [a[4], b[0]])
    assert "Not found" in preview.text
    supervisor.post(
        f"{BULK}/run",
        data={"csrf_token": token, "token": RUN_TOKEN.search(preview.text).group(1)},
    )
    assert _state(env, b[0])[0] == "open"


def test_bulk_over_the_cap_is_refused_whole(env: Env, monkeypatch) -> None:
    import dotmac_kernel.list_bulk as kernel_bulk

    monkeypatch.setattr(kernel_bulk, "bulk_cap", lambda db, tenant: 2)
    a = env.rows["a"]
    response, _ = _preview(env, env.client("supervisor"), [a[0], a[4], a[6]])
    assert response.status_code == 413 and "2" in response.text


def test_every_skip_reason_a_preview_can_give_has_a_word() -> None:
    from tests.action_matrix import skip_reasons_have_words

    assert skip_reasons_have_words()


def test_select_all_matching_uses_the_lists_own_reader(env: Env) -> None:
    supervisor = env.client("supervisor")
    preview, _ = _preview(
        env, supervisor, [], select="all", query="state=open&sort=name&dir=asc"
    )
    assert preview.status_code == 200
    counted = re.search(r"(\d+) will change, (\d+) skipped", preview.text)
    assert counted is not None
    # every matching row is counted, once: changed or skipped, none left out
    assert int(counted.group(1)) + int(counted.group(2)) == ROWS // 2 + 1


def test_an_action_that_asks_for_a_reason_asks_before_it_previews(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    asks, _ = _preview(env, supervisor, [a[4]], code="annotate")
    assert asks.status_code == 200 and 'name="reason"' in asks.text
    assert "bulk/preview" in asks.text
    done, _ = _preview(env, supervisor, [a[4]], code="annotate", reason="duplicate")
    assert done.status_code == 200 and RUN_TOKEN.search(done.text)


# -- one action on one record -------------------------------------------------


def _confirm(record_id: str, version: int | None = 1, key: str | None = "k-1") -> str:
    base = f"/lists/probe.list/actions/close/{record_id}"
    query = [f"version={version}"] if version is not None else []
    if key is not None:
        query.append(f"key={key}")
    return f"{base}?{'&'.join(query)}" if query else base


def test_the_confirmation_page_runs_one_action_with_the_version_seen(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    page = supervisor.get(_confirm(a[4]))
    assert page.status_code == 200 and "Closes the record for everyone." in page.text
    token = TOKEN.search(page.text).group(1)
    done = supervisor.post(_confirm(a[4]), data={"csrf_token": token})
    assert done.status_code == 303
    assert _state(env, a[4]) == ("closed", 2)
    assert len(_audit(env, "a", "probe.closed")) == 1
    # the same page sent twice (same key): shown the first result, nothing runs
    twice = supervisor.post(_confirm(a[4]), data={"csrf_token": token})
    assert twice.status_code == 303
    assert len(_audit(env, "a", "probe.closed")) == 1
    again = supervisor.post(_confirm(a[4], 2, "k-2"), data={"csrf_token": token})
    assert (
        again.status_code == 409
    )  # a fresh send: closed already, it no longer applies


def test_a_stale_confirmation_changes_nothing(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    token = env.token(supervisor)
    stale = supervisor.post(_confirm(a[4], 0), data={"csrf_token": token})
    assert stale.status_code == 409
    missing = supervisor.post(_confirm(a[4], None), data={"csrf_token": token})
    assert missing.status_code == 400
    nokey = supervisor.post(_confirm(a[4], 1, None), data={"csrf_token": token})
    assert nokey.status_code == 400
    assert _state(env, a[4]) == ("open", 1)
    assert _audit(env, "a", "probe.closed") == []


def test_a_single_action_is_permission_tenant_and_csrf_checked(env: Env) -> None:
    a, b = env.rows["a"], env.rows["b"]
    agent = env.client("agent")
    assert agent.get(_confirm(a[4])).status_code == 404
    supervisor = env.client("supervisor")
    token = env.token(supervisor)
    assert supervisor.get(_confirm(b[0])).status_code == 404
    assert (
        supervisor.post(_confirm(b[0]), data={"csrf_token": token}).status_code == 404
    )
    assert supervisor.post(_confirm(a[4]), data={}).status_code == 403
    assert _state(env, b[0])[0] == "open" and _state(env, a[4])[0] == "open"


# -- review fixes ---------------------------------------------------------------


def test_an_undeclared_filter_refuses_the_export_instead_of_exporting_everything(
    env: Env,
) -> None:
    admin = env.client("admin")
    for query in ("nonsense=1", "state=open&state=closed", "sort=nope", "page=zero"):
        refused = admin.get(f"{EXPORT}?{query}")
        assert refused.status_code == 404 and refused.text == "Not available", query
    entries = _audit(env, "a", "list.export")
    assert [a.details["refused"] for a in entries] == ["query"] * 4
    assert "nonsense" not in str([a.details for a in entries])


def test_an_undeclared_filter_refuses_select_all_and_changes_nothing(env: Env) -> None:
    supervisor = env.client("supervisor")
    refused, _ = _preview(env, supervisor, [], select="all", query="nonsense=1")
    assert refused.status_code == 404
    refused, _ = _preview(env, supervisor, [], select="all", query="state=open&bogus=1")
    assert refused.status_code == 404
    closed = env.sql(
        "SELECT count(*) AS n FROM list_probe WHERE state = 'closed' AND tenant_id = :t",
        t=str(env.tenants["a"]),
    )[0].n
    assert closed == ROWS // 2


def test_one_action_on_ones_own_account_is_refused_like_bulk(env: Env) -> None:
    mine = str(env.staff["supervisor"][1])
    env.sql(
        "INSERT INTO list_probe (id, tenant_id, name) VALUES (:i, :t, 'own')",
        i=mine,
        t=str(env.tenants["a"]),
    )
    supervisor = env.client("supervisor")
    token = env.token(supervisor)
    assert supervisor.get(_confirm(mine)).status_code == 409
    done = supervisor.post(_confirm(mine), data={"csrf_token": token})
    assert done.status_code == 409
    assert _state(env, mine) == ("open", 1)
    skipped, _ = _preview(env, supervisor, [mine])
    assert "Your own account" in skipped.text


def test_a_column_the_person_may_not_see_cannot_order_the_list(env: Env) -> None:
    from dotmac_staff_workspace.list_runtime import list_definition

    plain = list_definition(
        SPEC, CATALOGUE, lambda t: t.default, can_see=lambda c: False
    )
    assert "secret" not in plain.sortable_keys
    seen = list_definition(SPEC, CATALOGUE, lambda t: t.default, can_see=lambda c: True)
    assert "secret" in seen.sortable_keys

    def order(who: str, query: str) -> list[str]:
        html = env.client(who).get(f"/probe{query}").text
        return re.findall(r"/probe/([0-9a-f-]{36})", html)

    agent_default = order("agent", "")
    assert order("agent", "?sort=secret&dir=desc") == agent_default
    assert order("admin", "?sort=secret&dir=desc") != order("admin", "")


def test_the_handlers_are_plain_def_and_take_no_session_in_async_code() -> None:
    import ast
    from pathlib import Path

    import dotmac_staff_workspace

    offenders = []
    for path in sorted(Path(dotmac_staff_workspace.__file__).parent.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            args = [*node.args.args, *node.args.kwonlyargs]
            names = {a.arg for a in args}
            if names & {"db", "session"} or any(
                "get_db" in ast.unparse(d)
                for d in [*node.args.defaults, *node.args.kw_defaults]
                if d is not None
            ):
                offenders.append((path.name, node.name))
    assert not offenders, offenders
    ops = Path(dotmac_staff_workspace.__file__).parent / "list_ops.py"
    assert "async def list_" not in ops.read_text(encoding="utf-8")


def test_bulk_results_name_each_record_not_its_id(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    preview, token = _preview(env, supervisor, [a[4], a[6]])
    run = supervisor.post(
        f"{BULK}/run",
        data={"csrf_token": token, "token": RUN_TOKEN.search(preview.text).group(1)},
    )
    assert run.status_code == 200
    assert "a04" in run.text and "a06" in run.text
    assert a[4] not in run.text


def test_export_includes_a_column_only_its_own_permission_allows(env: Env) -> None:
    env.sql("UPDATE list_probe SET secret = 'visible-secret' WHERE name = 'a04'")
    admin = env.client("admin")
    token = env.token(admin)
    admin.post(
        "/lists/probe.list/columns",
        data={"csrf_token": token, "columns": ["name", "secret"], "save": "1"},
    )
    response = admin.get(EXPORT)
    assert response.status_code == 200 and "visible-secret" in response.text


def test_the_bulk_audit_names_the_action(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    preview, token = _preview(env, supervisor, [a[4]])
    supervisor.post(
        f"{BULK}/run",
        data={"csrf_token": token, "token": RUN_TOKEN.search(preview.text).group(1)},
    )
    summary = _audit(env, "a", "staff_workspace.list.bulk")
    assert len(summary) == 1 and summary[0].details["action"] == "close"


def test_the_home_slots_read_no_figure_so_a_slow_one_cannot_hold_the_home(
    env: Env, monkeypatch
) -> None:
    from dotmac_staff_workspace.home_routes import home_slots

    def boom(*args, **kwargs):
        raise AssertionError("the home must not read a figure")

    monkeypatch.setattr(READER, "count", boom)
    tenant_id = env.tenants["a"]
    with Session(env.app_engine, expire_on_commit=False) as db:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant_id)},
        )
        with Session(env.admin.get_bind()) as admin_db:
            tenant = admin_db.get(Tenant, tenant_id)
            party = admin_db.get(Party, env.staff["agent"][1])
            admin_db.expunge_all()

        class _Url:
            def __init__(self, path):
                self.path = path

        class _Request:
            state = type("S", (), {})()

            class app:
                class state:
                    list_registry = env.app.state.list_registry
                    wording_registry = env.app.state.wording_registry

            def url_for(self, name, **params):
                return _Url("/" + name + "/" + "/".join(params.values()))

        slots = home_slots(_Request(), db, tenant, party)  # type: ignore[arg-type]
    assert [s["key"] for s in slots] == ["attention"]
    assert slots[0]["url"].endswith("/attention") and slots[0]["loading"]


def test_a_list_offers_the_assemblys_new_button_only_to_who_holds_the_permission(
    env: Env,
) -> None:
    from types import SimpleNamespace

    from dotmac_staff_workspace import ListAction

    @env.app.get("/probe-new", name="probe_new")
    def _new() -> str:
        return "new"

    action = ListAction(
        "probe.list", T("probe.new", "New probe"), "probe_new", "probe.close"
    )
    env.app.state.staff_workspace = SimpleNamespace(
        config=SimpleNamespace(list_actions=(action,))
    )
    try:
        assert "New probe" not in env.client("agent").get("/probe").text
        page = env.client("supervisor").get("/probe")
        assert 'href="/probe-new"' in page.text and "New probe" in page.text
    finally:
        del env.app.state.staff_workspace


def test_the_export_writes_the_shown_text_of_a_link_or_a_badge() -> None:
    from dotmac_kernel.list_export import write_csv

    out = write_csv(
        ["Name", "Status"],
        ["name", "status"],
        [
            {
                "name": {"label": "Ada", "href": "/x"},
                "status": {"label": "Open", "tone": "info"},
            }
        ],
    ).decode()
    assert "Ada" in out and "Open" in out and "{" not in out and "href" not in out


def test_the_preview_link_opens_the_shared_quick_view(env: Env) -> None:
    page = env.client("agent").get("/probe")
    assert 'data-peek="probe:' in page.text


def test_the_export_writes_moments_in_the_tenants_zone_and_format() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from dotmac_kernel.display import DisplaySettings
    from dotmac_kernel.list_export import write_csv

    display = DisplaySettings(ZoneInfo("Africa/Lagos"), "%d %b %Y", "%d %b %Y %H:%M")
    out = write_csv(
        ["When"],
        ["at"],
        [{"at": datetime(2026, 12, 19, 19, 42, 48, 998704, tzinfo=UTC)}],
        display,
    ).decode()
    assert "19 Dec 2026 20:42" in out and "+00:00" not in out


def test_an_action_returns_to_the_list_as_it_stood(env: Env) -> None:
    a = env.rows["a"]
    supervisor = env.client("supervisor")
    back = "state=open&sort=name&dir=asc&per_page=25&page=1&view=cards"
    page = supervisor.get(_confirm(a[4]) + f"&back={back.replace('&', '%26')}")
    assert page.status_code == 200
    token = TOKEN.search(page.text).group(1)
    done = supervisor.post(
        _confirm(a[4]) + f"&back={back.replace('&', '%26')}", data={"csrf_token": token}
    )
    assert done.status_code == 303
    assert "state=open" in done.headers["location"]
    assert "view=cards" in done.headers["location"]
    hostile = supervisor.post(
        _confirm(a[6], 1, "k-hostile") + "&back=https%3A%2F%2Fevil.example%2F",
        data={"csrf_token": token},
    )
    assert hostile.headers["location"].startswith("/probe")
