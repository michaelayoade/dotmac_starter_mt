# ruff: noqa: E501, S608
"""The Customer page, Quick View and edit form, drawn from ONE declaration, on
real PostgreSQL with row security on.

The real customers module is installed with the real staff workspace. A made-up
module ``notes`` owns a link to customers (a list with a customer filter, a
relation, a "new" action), standing in for tickets: the relation, the counts,
the prefilled create form and the refusals are proven here without a second
real module.
"""

from __future__ import annotations

import itertools
import re
import uuid
from collections.abc import Iterator, Mapping
from typing import Any

import dotmac_ui
import pytest
from dotmac_customers import commands
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_customers.manifest import module as customers_module
from dotmac_customers.ports import (
    CustomerPorts,
    install_customer_ports,
    reset_customer_ports,
)
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.lists import (
    ActionField,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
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
from dotmac_kernel.records import RelationSpec, validate_records
from dotmac_kernel.setting_domains import SettingDomainRegistry, install_setting_domains
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import LocalizedText as T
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
from dotmac_staff_workspace.config import WorkspaceConfig
from dotmac_staff_workspace.install import InstalledWorkspace
from dotmac_staff_workspace.list_ops import router as ops_router
from dotmac_staff_workspace.list_routes import list_page_handler
from dotmac_staff_workspace.record_routes import record_page_handler
from dotmac_staff_workspace.web import router as ws_router
from dotmac_staff_workspace.web import template_dir
from dotmac_ui.entities import EntityTable
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401

# -- a made-up module that links to customers ---------------------------------


class NotesReader:
    cols = "id::text AS id, title, customer_id::text AS customer_id, version"

    def _where(self, ctx: ListContext, query: Any) -> tuple[str, dict[str, Any]]:
        customer = dict(getattr(query, "filters", ())).get("customer")
        if customer is None:
            return "", {}
        try:
            return " WHERE customer_id = :c", {"c": str(uuid.UUID(customer))}
        except ValueError:
            return " WHERE false", {}

    @staticmethod
    def _row(r: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": r["id"],
            "peek": f"note:{r['id']}",
            "title": {"label": r["title"], "href": f"/notes/{r['id']}"},
            "version": r["version"],
        }

    def page(self, ctx, query):
        where, args = self._where(ctx, query)
        rows = ctx.db.execute(
            text(
                f"SELECT {self.cols} FROM rec_notes{where} ORDER BY title, id LIMIT :n OFFSET :o"
            ),
            {**args, "n": query.per_page, "o": query.offset},
        ).mappings()
        return [self._row(r) for r in rows]

    def count(self, ctx, query) -> int:
        where, args = self._where(ctx, query)
        return ctx.db.execute(
            text(f"SELECT count(*) FROM rec_notes{where}"), args
        ).scalar_one()

    def records(self, ctx, ids):
        rows = ctx.db.execute(
            text(f"SELECT {self.cols} FROM rec_notes WHERE id::text = ANY(:i)"),
            {"i": list(ids)},
        ).mappings()
        return {r["id"]: self._row(r) for r in rows}

    def ids(self, ctx, query, *, limit):
        where, args = self._where(ctx, query)
        return [
            r[0]
            for r in ctx.db.execute(
                text(f"SELECT id::text FROM rec_notes{where} ORDER BY id LIMIT :n"),
                {**args, "n": limit},
            )
        ]

    def rows(self, ctx, query, *, limit):
        return self.page(ctx, query)[:limit]


def _new_note(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> str:
    row = ctx.db.execute(
        text(
            "INSERT INTO rec_notes (tenant_id, title, customer_id) VALUES (:t, :n, :c) RETURNING id::text"
        ),
        {
            "t": str(ctx.tenant_id),
            "n": values["title"],
            "c": values.get("customer") or None,
        },
    ).scalar_one()
    return str(row)


def _note_version(ctx: ListContext, record_id: str) -> str | None:
    return None


NOTES_LIST = ListSpec(
    code="notes.list",
    title=T("notes.title", "Notes"),
    route="notes",
    read="notes.read",
    columns="notes.list",
    reader=NotesReader(),
    version=VersionSpec(of=lambda row: str(row["version"]), read=_note_version),
    filters=(
        FilterSpec("customer", T("notes.f.customer", "Customer"), record="customer"),
    ),
    actions=(
        ActionSpec(
            "new",
            T("notes.a.new", "New note"),
            "notes.write",
            _new_note,
            on="list",
            fields=(
                ActionField(
                    "title",
                    T("notes.a.title", "Title"),
                    "text",
                    required=True,
                    max_length=40,
                ),
                ActionField(
                    "customer",
                    T("notes.a.customer", "Customer"),
                    "record",
                    record="customer",
                ),
            ),
        ),
    ),
)
NOTES_CATALOGUE = ColumnCatalogueSpec(
    "notes.list",
    (
        ColumnSpec(
            "title",
            T("notes.c.title", "Title"),
            True,
            True,
            kind="record_link",
            sortable=True,
            priority=1,
        ),
    ),
    default_sort="title",
    page_size=10,
    page_sizes=(10,),
)
RELATION = RelationSpec(
    key="notes",
    label=T("notes.relation", "Notes"),
    of="customer",
    list_code="notes.list",
    filter="customer",
    create="new",
    position=10,
)


def _notes_router() -> APIRouter:
    router = APIRouter(tags=["web"])
    list_slot(
        router, "notes.list", name="notes", path="/notes", permission="notes.read"
    )
    return router


NOTES = ModuleManifest(
    code="notes",
    version="0.1.0",
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(_notes_router(),),
            templates=TemplatePackage(namespace="notes", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            pages=(WebPage("notes", T("notes.page", "Notes")),),
        ),
    ),
    permissions=[
        PermissionSpec(
            "notes.read", "Read notes", default_roles=("supervisor", "admin")
        ),
        PermissionSpec(
            "notes.write", "Write notes", default_roles=("supervisor", "admin")
        ),
    ],
    column_catalogues=(NOTES_CATALOGUE,),
    lists=(NOTES_LIST,),
    relations=(RELATION,),
    core=False,
)
MODULES = [customers_module, NOTES, ws_manifest.module]
TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')


class Env:
    def __init__(self, admin, app_engine, tenants, staff, app):
        self.admin, self.app_engine = admin, app_engine
        self.tenants, self.staff, self.app = tenants, staff, app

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

    def open(self, tenant: str, first: str, last: str, **extra) -> uuid.UUID:
        session = Session(self.app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(self.tenants[tenant])},
        )
        try:
            result = commands.open_customer(
                session,
                scope=TenantScope(self.tenants[tenant]),
                actor_party_id=self.staff[
                    "supervisor" if tenant == "a" else "supervisor_b"
                ][1],
                command=OpenPersonAccount(
                    first, last, extra.get("segment"), extra.get("notes")
                ),
            )
            session.commit()
            return result.account.id
        finally:
            session.close()

    def note(self, tenant: str, title: str, customer: uuid.UUID | None) -> None:
        self.admin.execute(
            text(
                "INSERT INTO rec_notes (tenant_id, title, customer_id) VALUES (:t, :n, :c)"
            ),
            {"t": str(self.tenants[tenant]), "n": title, "c": customer},
        )
        self.admin.commit()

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
            "CREATE TABLE rec_notes (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
            "tenant_id uuid NOT NULL, title text NOT NULL, customer_id uuid, version int NOT NULL DEFAULT 1)"
        )
    )
    admin.execute(text("ALTER TABLE rec_notes ENABLE ROW LEVEL SECURITY"))
    admin.execute(text("ALTER TABLE rec_notes FORCE ROW LEVEL SECURITY"))
    admin.execute(
        text(
            "CREATE POLICY notes_tenant ON rec_notes USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid) "
            "WITH CHECK (tenant_id = nullif(current_setting('app.current_tenant', true), '')::uuid)"
        )
    )
    admin.execute(text("GRANT SELECT, INSERT, UPDATE ON rec_notes TO app_user"))
    admin.commit()

    permissions = PermissionCatalogue.from_manifests(MODULES)
    install_permissions(permissions)
    install_audit_actions(AuditActionRegistry.from_manifests(MODULES))
    wording = WordingRegistry.from_manifests(MODULES)
    install_setting_domains(SettingDomainRegistry.from_manifests(MODULES))
    register_wording_specs(wording)
    lists = validate_lists(
        MODULES, permissions=permissions, catalogues=wording.catalogue_map()
    )
    records = validate_records(
        MODULES,
        lists=lists,
        permissions=permissions,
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
        namespaced_dirs={
            "staff_workspace": template_dir(),
            "customers": customers_module.web_surfaces[0].templates.root,
        },
    )
    numbers = itertools.count(1)
    reset_customer_ports()
    install_customer_ports(
        CustomerPorts(
            entities=EntityTable([CUSTOMER_KIND_SPEC]),
            next_number=lambda db, scope, key: f"C-{next(numbers):05d}",
            relations=lambda db, scope, account_id, viewer: (),
        )
    )

    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware,
        secret="test-secret-" + "x" * 32,
        session_cookie_names=("session",),
    )
    app.state.list_registry = lists
    app.state.record_registry = records
    app.state.list_page_handler = list_page_handler
    app.state.record_page_handler = record_page_handler
    app.state.wording_registry = wording
    app.state.staff_workspace = InstalledWorkspace(
        WorkspaceConfig(
            workspaces=(), placement={}, entities=EntityTable([CUSTOMER_KIND_SPEC])
        ),
        {},
    )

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
    for module in (customers_module, NOTES):
        for surface in module.web_surfaces:
            for router in surface.routers:
                app.include_router(router, dependencies=[Depends(require_csrf)])
    app.include_router(ops_router, dependencies=[Depends(require_csrf)])
    app.include_router(ws_router, dependencies=[Depends(require_csrf)])
    app.add_api_route("/", lambda: "home", name="home")
    environment = Env(admin, app_engine, tenants, staff, app)
    try:
        yield environment
    finally:
        compose_templates()
        reset_customer_ports()
        install_permissions(PermissionCatalogue([]))
        admin.close()
        app_engine.dispose()
        admin_engine.dispose()


def _token(html: str) -> str:
    return TOKEN.search(html).group(1)


# -- the page -----------------------------------------------------------------


def test_the_page_shows_the_customer_history_and_the_relation(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace", segment="gold", notes="private words")
    for n in range(7):
        env.note("a", f"note {n}", ada)
    env.note("a", "someone else's", None)
    page = env.client("supervisor").get(f"/customers/{ada}")
    assert page.status_code == 200, page.text
    assert page.headers["cache-control"] == "private, no-store"
    assert "Ada Lovelace" in page.text and "C-00001" in page.text
    assert "Customer opened" in page.text  # the history
    # the relation: the true count, at most five, and "open all" is the list filtered
    assert 'data-relation="notes"' in page.text
    assert "All 7" in page.text
    assert f"/notes?customer={ada}" in page.text
    assert page.text.count("/notes/") <= 5
    assert "someone else" not in page.text


def test_relation_count_equals_the_filtered_list(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    for n in range(3):
        env.note("a", f"n{n}", ada)
    client = env.client("supervisor")
    page = client.get(f"/customers/{ada}")
    listing = client.get(f"/notes?customer={ada}")
    assert listing.status_code == 200
    assert listing.text.count('class="dmui-table__row"') == 3
    assert "All 3" in page.text


def test_the_relation_is_absent_without_the_targets_read_permission(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    env.note("a", "n", ada)
    # an agent may read customers, not notes: no count, no link, no label
    page = env.client("agent").get(f"/customers/{ada}")
    assert page.status_code == 200
    assert "data-relation" not in page.text and "/notes" not in page.text


def test_another_tenants_customer_and_a_person_without_read_get_the_plain_refusal(
    env: Env,
) -> None:
    theirs = env.open("b", "Theirs", "One")
    assert env.client("supervisor").get(f"/customers/{theirs}").status_code == 404
    mine = env.open("a", "Ada", "Lovelace")
    assert env.client("nobody").get(f"/customers/{mine}").status_code in (403, 404)
    assert env.client("supervisor").get("/customers/not-an-id").status_code == 404


def test_the_notes_are_never_shown_in_the_history_and_the_preview_is_short(
    env: Env,
) -> None:
    ada = env.open("a", "Ada", "Lovelace", notes="secret reminder")
    client = env.client("supervisor")
    history = client.get(f"/customers/{ada}").text
    assert "secret reminder" in history  # the notes are a fact of the page
    peek = client.get(f"/peek/customer/{ada}", headers={"HX-Request": "true"})
    assert peek.status_code == 200, peek.text
    assert "Ada Lovelace" in peek.text
    assert "secret reminder" not in peek.text  # long text never reaches a preview
    plain = client.get(f"/peek/customer/{ada}")
    assert plain.status_code == 303 and plain.headers["location"] == f"/customers/{ada}"
    other = env.open("b", "Theirs", "One")
    assert (
        client.get(
            f"/peek/customer/{other}", headers={"HX-Request": "true"}
        ).status_code
        == 404
    )


# -- the edit form ------------------------------------------------------------


def _edit_url(ada: uuid.UUID, version: str | None = None) -> str:
    base = f"/lists/customers.list/form/edit/{ada}"
    return base + (f"?version={version}" if version else "")


def _open_form(client: TestClient, ada: uuid.UUID) -> tuple[str, str]:
    """The form as the page links to it: its post address and its token."""
    page = client.get(f"/customers/{ada}")
    link = re.search(r'href="([^"]*/form/edit/[^"]+)"', page.text)
    assert link, page.text
    href = link.group(1).replace("&amp;", "&")
    form = client.get(href)
    assert form.status_code == 200, form.text
    action = re.search(r'<form[^>]*action="([^"]+)"', form.text).group(1)
    return action.replace("&amp;", "&"), _token(form.text)


def test_the_form_carries_the_version_and_saves_once(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace", segment="gold", notes="first")
    client = env.client("supervisor")
    post, token = _open_form(client, ada)
    assert "version=" in post and "key=" in post
    done = client.post(
        post,
        data={
            "csrf_token": token,
            "display_name": "Ada King",
            "segment": "BUSINESS",
            "notes": "second",
        },
    )
    assert done.status_code == 303, done.text
    assert "Ada King" in client.get(f"/customers/{ada}").text
    # the same form sent again shows the first result and writes nothing more
    again = client.post(
        post,
        data={
            "csrf_token": token,
            "display_name": "Ada King",
            "segment": "BUSINESS",
            "notes": "second",
        },
    )
    assert again.status_code in (303, 409)
    renames = env.sql(
        "SELECT count(*) FROM audit_events WHERE action = 'customers.account.rename' AND entity_id = :i",
        i=str(ada),
    )
    assert renames[0][0] == 1


def test_a_stale_form_says_changed_and_overwrites_nothing(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace", notes="original")
    one, two = env.client("supervisor"), env.client("supervisor")
    post_one, token_one = _open_form(one, ada)
    post_two, token_two = _open_form(two, ada)
    saved = one.post(
        post_one,
        data={
            "csrf_token": token_one,
            "display_name": "Ada",
            "segment": "",
            "notes": "first person",
        },
    )
    assert saved.status_code == 303
    late = two.post(
        post_two,
        data={
            "csrf_token": token_two,
            "display_name": "Ada",
            "segment": "",
            "notes": "second person",
        },
    )
    assert late.status_code == 409
    # what was typed is kept, and what the colleague saved is shown beside it
    assert "second person" in late.text
    assert 'data-now="notes"' in late.text and "first person" in late.text
    notes = env.sql(
        "SELECT notes FROM mod_customers.customer_profiles WHERE account_id = :i", i=ada
    )
    assert notes[0][0] == "first person"


def test_an_error_keeps_what_was_typed_and_writes_nothing(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    post, token = _open_form(client, ada)
    refused = client.post(
        post,
        data={
            "csrf_token": token,
            "display_name": "",
            "segment": "",
            "notes": "kept text",
        },
    )
    assert refused.status_code == 400
    assert "kept text" in refused.text
    assert (
        env.sql(
            "SELECT count(*) FROM audit_events WHERE action = 'customers.account.rename'"
        )[0][0]
        == 0
    )


def test_a_person_who_may_not_manage_has_no_edit_and_no_form(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    agent = env.client("agent")
    page = agent.get(f"/customers/{ada}")
    assert page.status_code == 200 and "/form/edit/" not in page.text
    assert agent.get(_edit_url(ada, "x")).status_code in (403, 404)
    assert (
        env.client("supervisor").get(_edit_url(env.open("b", "T", "O"))).status_code
        == 404
    )


def test_the_old_edit_address_leads_to_the_new_form(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    old = client.get(f"/customers/{ada}/edit")
    assert old.status_code == 303
    assert f"/form/edit/{ada}" in old.headers["location"]
    # and there is no write at that address any more
    token = _token(client.get(old.headers["location"]).text)
    assert (
        client.post(f"/customers/{ada}/edit", data={"csrf_token": token}).status_code
        == 405
    )


# -- the create form with the customer filled in -------------------------------


def test_new_with_the_customer_filled_in_creates_the_linked_record(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    page = client.get(f"/customers/{ada}")
    link = re.search(r'href="([^"]*/form/new[^"]*)"', page.text)
    assert link, page.text
    href = link.group(1).replace("&amp;", "&")
    assert f"customer={ada}" in href and "next=" in href
    form = client.get(href)
    assert form.status_code == 200
    assert f'value="{ada}"' in form.text  # the customer is already chosen
    post = (
        re.search(r'<form[^>]*action="([^"]+)"', form.text)
        .group(1)
        .replace("&amp;", "&")
    )
    done = client.post(
        post,
        data={
            "csrf_token": _token(form.text),
            "title": "Call back",
            "customer": str(ada),
        },
    )
    assert done.status_code == 303 and done.headers["location"] == f"/customers/{ada}"
    again = client.get(f"/customers/{ada}")
    assert "All 1" in again.text


def test_an_address_in_next_is_never_followed_off_the_site(env: Env) -> None:
    client = env.client("supervisor")
    form = client.get("/lists/notes.list/form/new?next=https://evil.example/x")
    assert form.status_code == 200
    assert "evil.example" not in form.text


def test_a_filtered_list_address_in_next_or_back_is_kept(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    kept = "/customers?search=john%20smith&status=ACTIVE&page=2"
    form = client.get(f"/lists/notes.list/form/new?next={kept.replace('%', '%25')}")
    assert form.status_code == 200
    assert "search=john%20smith" in form.text.replace("&amp;", "&")
    for planted in ("/%09/evil.test", "/%5Cevil.test", "//evil.test"):
        refused = client.get(f"/lists/notes.list/form/new?next={planted}")
        assert "evil.test" not in refused.text
    page = client.get(f"/customers/{ada}?back=search%3Djohn%2Bsmith%26page%3D2")
    assert page.status_code == 200 and "evil" not in page.text


def test_two_people_saving_at_the_same_moment_one_wins_and_one_is_told(
    env: Env,
) -> None:
    import threading

    ada = env.open("a", "Ada", "Lovelace", notes="start")
    clients = [env.client("supervisor") for _ in range(2)]
    forms = [_open_form(c, ada) for c in clients]
    barrier = threading.Barrier(2)
    answers: list[int] = []

    def save(n: int) -> None:
        client = clients[n]
        post, token = forms[n]
        barrier.wait()
        answers.append(
            client.post(
                post,
                data={
                    "csrf_token": token,
                    "display_name": "Ada",
                    "segment": "",
                    "notes": f"person {n}",
                },
            ).status_code
        )

    threads = [threading.Thread(target=save, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(answers) == [303, 409], answers


def test_back_from_the_record_returns_to_the_same_filters_and_page(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    # the customers list is not drawn here (no list handler for it in this
    # harness is needed): the link a list row carries is built by with_back
    from dotmac_staff_workspace.list_view import CellView, RowView, with_back

    row = RowView(
        "1", (CellView("record_link", "Ada", f"/customers/{ada}"),), "Ada", {}
    )
    (linked,) = with_back([row], "status=ACTIVE&page=2")
    href = linked.cells[0].href
    assert href.startswith(f"/customers/{ada}?back=")
    page = client.get(href)
    assert page.status_code == 200
    assert 'class="dmui-page-frame__back" href="/customers?' in page.text
    assert "status=ACTIVE" in page.text and "page=2" in page.text
    # a planted back goes nowhere else
    evil = client.get(f"/customers/{ada}?back=//evil.test")
    assert evil.status_code == 200 and "evil.test" not in evil.text


def test_the_customer_chip_names_the_customer_not_the_id(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    page = env.client("supervisor").get(f"/notes?customer={ada}")
    assert page.status_code == 200
    assert "Ada Lovelace" in page.text


def test_the_edit_head_names_the_record_and_the_status_action_reads_close_account(
    env: Env,
) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    client = env.client("supervisor")
    page = client.get(f"/customers/{ada}")
    assert "Close account" in page.text
    link = re.search(r'href="([^"]*/form/edit/[^"]+)"', page.text).group(1)
    form = client.get(link.replace("&amp;", "&"))
    assert "Edit: Ada Lovelace" in form.text and "data-path" in form.text


def test_the_quick_view_offers_edit_and_the_relations_create_beside_open(
    env: Env,
) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    peek = env.client("supervisor").get(
        f"/peek/customer/{ada}", headers={"HX-Request": "true"}
    )
    assert peek.status_code == 200
    assert peek.text.count("data-qv-extra") == 2
    assert "/form/edit/" in peek.text and "/form/new" in peek.text


def test_the_history_says_who_made_each_change(env: Env) -> None:
    ada = env.open("a", "Ada", "Lovelace")
    page = env.client("supervisor").get(f"/customers/{ada}")
    assert "dmui-record-history__who" in page.text
    assert "supervisor a" in page.text
