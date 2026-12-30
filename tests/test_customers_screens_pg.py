# ruff: noqa: E501
"""Customer screens, commands and audit on real PostgreSQL with RLS on.

A bare FastAPI app mounts the module's real router the way the surface runtime
does (every route gets the kernel CSRF dependency), with a fixed identity per
request and the ``app_user`` role scoped by ``app.current_tenant``. Requires
``TEST_DATABASE_URL`` (skipped without it).

The record page is rendered with small stand-ins for the shared macros, which
print what the real ones are handed.
"""

from __future__ import annotations

import itertools
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import dotmac_customers
import pytest
from dotmac_customers import commands, service
from dotmac_customers.contracts import (
    PARTY_SYSTEM,
    AccountStatus,
    Conflict,
    OpenPersonAccount,
    PartyReferenceRole,
)
from dotmac_customers.lists import CREATE
from dotmac_customers.manifest import module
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
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.middleware.csrf import CSRFMiddleware, require_csrf
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import require_web_party
from dotmac_ui.entities import EntityKindSpec, EntityTable
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401

HOLDER = PartyReferenceRole.ACCOUNT_HOLDER

# ── stand-ins for the shared macros (same signatures, visible output) ───────

FAKE_MACROS = {
    "components/page_frame.html": """
{% macro page_frame(title, back_href=none, back_label=none, actions=(), badges=(), count=none) -%}
<section><h1>{{ title }}</h1>{% if count %}<span class="dmui-page-frame__count">{{ count }}</span>{% endif %}{% for b in badges %}<span data-tone="{{ b.tone }}">{{ b.label }}</span>{% endfor %}{% for a in actions %}<a data-action href="{{ a.href }}">{{ a.label }}</a>{% endfor %}
{{ caller() if caller else "" }}</section>{%- endmacro %}""",
    "components/data_table.html": """
{% macro data_table(columns, rows, query=none, base_url="", label="", empty_title="No records") -%}
<table data-columns="{{ columns | map(attribute='key') | join(',') }}">
{% for r in rows %}<tr data-row>{{ caller(r) }}</tr>{% else %}<tr data-empty>{{ empty_title }}</tr>{% endfor %}
</table>{%- endmacro %}
{% macro data_cell(kind="") -%}<td>{{ caller() }}</td>{%- endmacro %}""",
    "components/record_layout.html": """
{% macro record_panel(title, title_href=none, peek=none) -%}<div data-panel="{{ title }}">{{ caller() }}</div>{%- endmacro %}
{% macro record_facts(facts, links=none) -%}{% for f in facts %}<div data-fact="{{ f.label }}">{{ f.text }}</div>{% endfor %}{%- endmacro %}
{% macro record_actions() -%}<div>{{ caller() if caller is defined else "" }}</div>{%- endmacro %}""",
    "components/pagination.html": """
{% macro pagination(meta, query, base_url) -%}
<nav data-page="{{ meta.page }}" data-pages="{{ meta.total_pages }}" data-items="{{ meta.total_items }}"></nav>{%- endmacro %}""",
    "components/filter_form.html": """
{% macro filter_form(view, direction_labels=none) -%}
<form method="get" action="{{ view.action }}" data-filter>{{ caller() if caller else "" }}</form>{%- endmacro %}""",
    "components/entity_link.html": """
{% macro entity_link(link) -%}
{%- if link.href %}<a data-peek="{{ link.peek or '' }}" href="{{ link.href }}">{{ link.label }}</a>{% else %}<span>{{ link.label }}</span>{% endif -%}
{%- endmacro %}""",
    "components/status_badge.html": """
{% macro status_badge(label="", tone="neutral") -%}<span data-tone="{{ tone }}">{{ label }}</span>{%- endmacro %}""",
    "components/relation_panel.html": """
{% macro relation_panel(relations) -%}
{% for r in relations %}<div data-relation="{{ r.key }}" data-count="{{ (r.count.value if r.count.is_present else r.count.placeholder) if r.count else '' }}" data-href="{{ r.href or '' }}"></div>{% endfor %}
{%- endmacro %}""",
    "components/form_fields.html": """
{% macro csrf_field(token) -%}<input type="hidden" name="csrf_token" value="{{ token }}">{%- endmacro %}
{% macro text_field(name, label, value="", error=none, required=false, kind="text", autocomplete=none) -%}
<input name="{{ name }}" value="{{ value }}">{% if error %}<em data-error="{{ name }}">{{ error }}</em>{% endif %}{%- endmacro %}
{% macro textarea_field(name, label, value="", error=none, required=false, rows=4) -%}
<textarea name="{{ name }}">{{ value }}</textarea>{% if error %}<em data-error="{{ name }}">{{ error }}</em>{% endif %}{%- endmacro %}
{% macro select_field(name, label, options, value="", error=none, required=false, blank_label=none) -%}
<select name="{{ name }}">{% for v, l in options %}<option value="{{ v }}">{{ l }}</option>{% endfor %}</select>{% if error %}<em data-error="{{ name }}">{{ error }}</em>{% endif %}{%- endmacro %}
{% macro checkbox_field(name, label, checked=false, value="true", error=none) -%}{%- endmacro %}
{% macro form_actions(submit_label, cancel_href=none, cancel_label="Cancel") -%}<button>{{ submit_label }}</button>{%- endmacro %}""",
}


def _write_templates(root: Path) -> tuple[Path, Path]:
    components = root / "ui"
    for name, body in FAKE_MACROS.items():
        target = components / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    assembly = root / "assembly" / "layouts"
    assembly.mkdir(parents=True, exist_ok=True)
    (assembly / "admin.html").write_text(
        "{% block admin_content %}{% endblock %}", encoding="utf-8"
    )
    return components, root / "assembly"


# ── the environment ─────────────────────────────────────────────────────────


class Env:
    def __init__(self, admin: Session, app_engine, tenants, staff, app: FastAPI):
        self.admin = admin
        self.app_engine = app_engine
        self.tenants = tenants  # name -> uuid
        self.staff = staff  # name -> (tenant name, party id)
        self.app = app
        self.relations_for: Callable = lambda account_id: ()

    def client(self, who: str, **kwargs) -> TestClient:
        tenant, party = self.staff[who]
        client = TestClient(
            self.app,
            headers={
                "x-test-tenant": str(self.tenants[tenant]),
                "x-test-party": str(party),
            },
            follow_redirects=False,
            **kwargs,
        )
        return client

    def session(self, tenant: str) -> Session:
        session = Session(self.app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(self.tenants[tenant])},
        )
        return session

    def audit(self, tenant: str, action: str | None = None) -> list[tuple]:
        self.admin.rollback()
        rows = self.admin.execute(
            text(
                "SELECT action, entity_id, actor_id, details FROM audit_events "
                "WHERE tenant_id = :t AND action LIKE 'customers.%' ORDER BY created_at, id"
            ),
            {"t": self.tenants[tenant]},
        ).all()
        return [r for r in rows if action is None or r[0] == action]

    def count(self, table: str, tenant: str) -> int:
        self.admin.rollback()
        return self.admin.execute(
            text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"),  # noqa: S608
            {"t": self.tenants[tenant]},
        ).scalar_one()


@pytest.fixture
def env(
    kept_catalogues: None,
    migrated_customers,  # noqa: F811
    tmp_path,
    monkeypatch,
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
            staff[f"{who}_{name}" if name == "b" else who] = (name, party.id)
    admin.commit()

    install_permissions(PermissionCatalogue.from_manifests([module]))
    install_audit_actions(AuditActionRegistry.from_manifests([module]))

    components, assembly = _write_templates(tmp_path)
    compose_templates(
        assembly_dir=assembly,
        namespaced_dirs={
            "dotmac_ui": components,
        },
    )

    numbers = itertools.count(1)
    holder: dict[str, object] = {}
    environment: Env

    def relations(db, scope, account_id, viewer):
        return tuple(environment.relations_for(account_id))

    reset_customer_ports()
    install_customer_ports(
        CustomerPorts(
            entities=EntityTable(
                [
                    CUSTOMER_KIND_SPEC,
                    EntityKindSpec(
                        "ticket", "/admin/tickets/{id}", "tickets.read", True
                    ),
                ]
            ),
            next_number=lambda db, scope, key: f"C-{next(numbers):05d}",
            relations=relations,
        )
    )

    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(
        CSRFMiddleware,
        secret="test-secret-" + "x" * 32,
        session_cookie_names=("session",),
    )

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        header = request.headers.get("x-test-tenant")
        if header:
            admin_session = Session(admin_engine)
            tenant = admin_session.get(Tenant, uuid.UUID(header))
            admin_session.expunge(tenant)
            admin_session.close()
            request.state.tenant = tenant
        return await call_next(request)

    def _db(request: Request) -> Iterator[Session]:
        tenant = request.state.tenant
        session = Session(app_engine, expire_on_commit=False)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant.id)},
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
    app.include_router(
        module.web_surfaces[0].routers[0], dependencies=[Depends(require_csrf)]
    )

    environment = Env(admin, app_engine, tenants, staff, app)
    holder["env"] = environment
    try:
        yield environment
    finally:
        compose_templates()
        reset_customer_ports()
        install_permissions(PermissionCatalogue([]))
        admin.close()
        app_engine.dispose()
        admin_engine.dispose()


# ── helpers ─────────────────────────────────────────────────────────────────


def _open(env: Env, tenant: str, first: str, last: str, **extra) -> uuid.UUID:
    session = env.session(tenant)
    try:
        result = commands.open_customer(
            session,
            scope=TenantScope(env.tenants[tenant]),
            actor_party_id=env.staff["supervisor" if tenant == "a" else "supervisor_b"][
                1
            ],
            command=OpenPersonAccount(
                first, last, extra.get("segment"), extra.get("notes")
            ),
        )
        session.commit()
        return result.account.id
    finally:
        session.close()


def _ids(html: str) -> list[str]:
    return re.findall(r'href="/admin/customers/([0-9a-f-]{36})"', html)


# ── permissions and CSRF ────────────────────────────────────────────────────


def test_every_route_refuses_a_person_without_the_permission(env):
    account = _open(env, "a", "Ada", "Lovelace")
    nobody = env.client("nobody")
    assert nobody.get("/customers").status_code == 403
    assert nobody.get(f"/customers/{account}").status_code == 403
    assert nobody.get(f"/customers/{account}/edit").status_code == 403
    # the legacy edit and status posts are gone: the address answers 405
    for path in (f"/customers/{account}/edit", f"/customers/{account}/status"):
        assert nobody.post(path, data={"csrf_token": "x"}).status_code in (
            403,
            404,
            405,
        )
    assert env.count("mod_customers.customer_accounts", "a") == 1


def test_an_agent_reads_but_cannot_manage(env):
    account = _open(env, "a", "Ada", "Lovelace")
    agent = env.client("agent")
    assert agent.get(f"/customers/{account}/edit").status_code == 403
    assert len(env.audit("a", "customers.account.status")) == 0


# ── the four actions, each with an audit entry ──────────────────────────────


def test_a_refused_new_customer_writes_nothing(env):
    session = env.session("a")
    try:
        ctx = SimpleNamespace(
            db=session,
            tenant_id=env.tenants["a"],
            actor=SimpleNamespace(id=env.staff["supervisor"][1]),
            can=lambda _: True,
        )
        with pytest.raises(ActionRefused):
            CREATE.command(ctx, "", {"first_name": "Ada", "last_name": ""}, None)
        session.commit()
    finally:
        session.close()
    assert env.count("mod_customers.customer_accounts", "a") == 0
    assert env.audit("a") == []


def test_an_audit_failure_leaves_no_person_account_or_number_behind(env, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("audit store down")

    monkeypatch.setattr(commands, "write_audit_event", broken)
    session = env.session("a")
    with pytest.raises(RuntimeError):
        commands.open_customer(
            session,
            scope=TenantScope(env.tenants["a"]),
            actor_party_id=env.staff["supervisor"][1],
            command=OpenPersonAccount("Ada", "Lovelace"),
        )
    session.rollback()
    session.close()
    assert env.count("mod_customers.customer_accounts", "a") == 0
    assert env.count("parties", "a") == 3  # only the three staff


def test_opening_the_same_name_twice_makes_two_customers(env):
    a = _open(env, "a", "Ada", "Lovelace")
    b = _open(env, "a", "Ada", "Lovelace")
    assert a != b and env.count("mod_customers.customer_accounts", "a") == 2


# ── lists, counts, search ───────────────────────────────────────────────────


def test_another_tenants_customer_is_not_found_everywhere(env):
    theirs = _open(env, "b", "Theirs", "One")
    sup = env.client("supervisor")
    assert sup.get(f"/customers/{theirs}/edit").status_code in (303, 404)
    assert env.audit("b", "customers.account.rename") == []
    assert env.audit("b", "customers.account.status") == []
    row = env.admin.execute(
        text(
            "SELECT display_name, status FROM mod_customers.customer_accounts WHERE id = :i"
        ),
        {"i": theirs},
    ).one()
    assert tuple(row) == ("Theirs One", "new")


# ── identity and numbering ──────────────────────────────────────────────────


def test_each_customer_is_a_kernel_person_holding_one_numbered_account(env):
    a = _open(env, "a", "Ada", "Lovelace")
    _open(env, "a", "Grace", "Hopper")
    rows = env.admin.execute(
        text(
            "SELECT account_number FROM mod_customers.customer_accounts WHERE tenant_id = :t ORDER BY 1"
        ),
        {"t": env.tenants["a"]},
    ).all()
    assert [r[0] for r in rows] == ["C-00001", "C-00002"]
    session = env.session("a")
    try:
        holder = service.holder_party_id(
            session, scope=TenantScope(env.tenants["a"]), account_id=a
        )
        assert uuid.UUID(holder)
        duplicate = service.get_account_by_party_reference(
            session,
            scope=TenantScope(env.tenants["a"]),
            party_system=PARTY_SYSTEM,
            party_reference=holder,
            role=HOLDER,
        )
        assert duplicate.id == a
    finally:
        session.close()


def test_scope_is_taken_from_the_session_when_none_is_passed(env):
    account = _open(env, "a", "Ada", "Lovelace")
    foreign = _open(env, "b", "Foreign", "Person")
    session = env.session("a")
    try:
        assert service.tenant_scope_of(session) == TenantScope(env.tenants["a"])
        viewer = dotmac_customers.screens.PreviewViewer("p", lambda code: True)
        assert (
            dotmac_customers.load_customer_preview(session, str(account), viewer)
            is not None
        )
        assert (
            dotmac_customers.load_customer_preview(session, str(foreign), viewer)
            is None
        )
        hits = dotmac_customers.search_customers(session, "Person", 5, viewer)
        assert hits == ()  # tenant B's customer is invisible to tenant A's session
    finally:
        session.close()


def test_a_conflicting_status_change_is_judged_against_the_committed_status(env):
    account = _open(env, "a", "Ada", "Lovelace")
    actor = env.staff["supervisor"][1]
    scope = TenantScope(env.tenants["a"])
    first, second = env.session("a"), env.session("a")
    try:
        commands.change_customer_status(
            first,
            scope=scope,
            actor_party_id=actor,
            account_id=account,
            target=AccountStatus.CLOSED,
        )
        first.commit()
        with pytest.raises(Conflict):
            commands.change_customer_status(
                second,
                scope=scope,
                actor_party_id=actor,
                account_id=account,
                target=AccountStatus.SUSPENDED,
            )
    finally:
        first.close()
        second.close()
    assert len(env.audit("a", "customers.account.status")) == 1
