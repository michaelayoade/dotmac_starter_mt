# ruff: noqa: E501, B023
"""Two simultaneous status changes against a real server process.

A uvicorn process serves the module's router over throwaway PostgreSQL (RLS
on). Each round, two clients move one customer at the same time from the same
shown status. Exactly one wins; the other is told the customer changed since it
was shown; the server stays answering. Requires ``TEST_DATABASE_URL``.
"""

from __future__ import annotations

import ast
import inspect
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import dotmac_customers
import httpx
import pytest
from dotmac_customers import commands
from dotmac_customers.contracts import OpenPersonAccount
from dotmac_customers.manifest import module
from dotmac_customers.ports import (
    CustomerPorts,
    install_customer_ports,
    reset_customer_ports,
)
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_ui.entities import EntityTable
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_customers_screens_pg import _write_templates

REPO = Path(__file__).resolve().parent.parent
ROUNDS = 6

SERVER = r"""
import os, uuid
import uvicorn
from dotmac_settings_admin import specs  # noqa: F401  registers the display setting specs
from dotmac_customers.manifest import module
from dotmac_customers.ports import CustomerPorts, install_customer_ports
from dotmac_customers.presentation import CUSTOMER_KIND_SPEC
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.deps import get_db
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.middleware.csrf import CSRFMiddleware, require_csrf
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.source_applications import (
    SourceApplicationRegistry, install_host_application, install_source_applications)
from dotmac_kernel.templating import compose_templates
from dotmac_kernel.web_deps import require_web_party
from dotmac_ui.entities import EntityTable
from fastapi import Depends, FastAPI, Request
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

env = os.environ
admin_engine = create_engine(env["ADMIN_URL"])
app_engine = create_engine(env["APP_URL"], pool_size=20)
with Session(admin_engine) as s:
    tenant = s.get(Tenant, uuid.UUID(env["TENANT_ID"])); s.expunge(tenant)
    party = s.get(Party, uuid.UUID(env["PARTY_ID"])); s.expunge(party)
install_source_applications(SourceApplicationRegistry({"dotmac_starter_mt"}))
install_host_application("dotmac_starter_mt")
install_permissions(PermissionCatalogue.from_manifests([module]))
install_audit_actions(AuditActionRegistry.from_manifests([module]))
from pathlib import Path
compose_templates(assembly_dir=Path(env["ASM_DIR"]), namespaced_dirs={
    "customers": module.web_surfaces[0].templates.root, "dotmac_ui": Path(env["UI_DIR"])})
install_customer_ports(CustomerPorts(
    entities=EntityTable([CUSTOMER_KIND_SPEC]),
    next_number=lambda db, scope, key: "S-" + uuid.uuid4().hex[:10],
    relations=lambda *a: ()))
app = FastAPI()
register_error_handlers(app)
app.add_middleware(CSRFMiddleware, secret="test-secret-" + "x" * 32, session_cookie_names=("session",))

@app.middleware("http")
async def _tenant(request: Request, call_next):
    request.state.tenant = tenant
    return await call_next(request)

def _db(request: Request):
    session = Session(app_engine, expire_on_commit=False)
    session.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant.id)})
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback(); raise
    finally:
        session.close()

app.dependency_overrides[get_db] = _db
app.dependency_overrides[require_web_party] = lambda: party
app.include_router(module.web_surfaces[0].routers[0], dependencies=[Depends(require_csrf)])

@app.get("/health")
def health():
    return {"ok": True}

uvicorn.run(app, host="127.0.0.1", port=int(env["PORT"]), log_level="warning")
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_no_async_handler_takes_a_database_session() -> None:
    package = Path(inspect.getfile(dotmac_customers)).parent
    offenders: list[str] = []
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AsyncFunctionDef):
                args = [*node.args.args, *node.args.kwonlyargs]
                for arg in args:
                    note = ast.unparse(arg.annotation) if arg.annotation else ""
                    if arg.arg in {"db", "session"} or "Session" in note:
                        offenders.append(f"{path.name}:{node.name}")
    assert not offenders
    web = ast.parse((package / "web.py").read_text(encoding="utf-8"))
    handlers = [
        n
        for n in ast.walk(web)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(d, ast.Call) and getattr(d.func, "attr", "") in {"get", "post"}
            for d in n.decorator_list
        )
    ]
    assert handlers and not [
        h.name for h in handlers if isinstance(h, ast.AsyncFunctionDef)
    ]


@pytest.fixture
def server(migrated_customers, tmp_path) -> Iterator[dict]:  # noqa: F811
    admin_url, app_url = migrated_customers
    admin_engine = create_engine(admin_url)
    with Session(admin_engine, expire_on_commit=False) as admin:
        tenant = Tenant(id=uuid.uuid4(), slug=f"s-{uuid.uuid4().hex[:6]}", name="s")
        admin.add(tenant)
        admin.flush()
        role = Role(tenant_id=tenant.id, slug="supervisor", name="supervisor")
        admin.add(role)
        party = Party(
            tenant_id=tenant.id,
            party_type=PartyType.person,
            display_name="Sup",
            email="sup@example.com",
        )
        admin.add(party)
        admin.flush()
        admin.add(PartyPerson(party_id=party.id, first_name="Sup", last_name="One"))
        admin.add(
            PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role.id)
        )
        admin.commit()
    ui_dir, assembly = _write_templates(tmp_path)
    script = tmp_path / "server_main.py"
    script.write_text(SERVER, encoding="utf-8")
    port = _free_port()
    log = tmp_path / "server.log"
    environment = {
        **os.environ,
        "ADMIN_URL": admin_url,
        "APP_URL": app_url,
        "TENANT_ID": str(tenant.id),
        "PARTY_ID": str(party.id),
        "UI_DIR": str(ui_dir),
        "ASM_DIR": str(assembly),
        "PORT": str(port),
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script)],
        env=environment,
        cwd=str(tmp_path),
        stdout=subprocess.DEVNULL,
        stderr=log.open("wb"),
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail(log.read_text()[-2000:])
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            pytest.fail("server did not start")
        yield {
            "base": base,
            "tenant": tenant.id,
            "party": party.id,
            "app_url": app_url,
            "admin_engine": admin_engine,
            "log": log,
        }
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        admin_engine.dispose()


def _seed_customer(info: dict) -> uuid.UUID:
    reset_customer_ports()
    install_customer_ports(
        CustomerPorts(
            EntityTable([CUSTOMER_KIND_SPEC]),
            lambda db, scope, key: "T-" + uuid.uuid4().hex[:10],
            lambda *a: (),
        )
    )
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    engine = create_engine(info["app_url"])
    try:
        with Session(engine, expire_on_commit=False) as session:
            session.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(info["tenant"])},
            )
            result = commands.open_customer(
                session,
                scope=TenantScope(info["tenant"]),
                actor_party_id=info["party"],
                command=OpenPersonAccount("Race", "Condition"),
            )
            session.commit()
            return result.account.id
    finally:
        engine.dispose()
        reset_customer_ports()
