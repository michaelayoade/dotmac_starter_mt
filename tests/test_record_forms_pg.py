"""Forms and record pages of a kind with lines, an added block, a step and a
hidden password, through the shared routes on PostgreSQL."""

from __future__ import annotations

import re
import uuid
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar

import dotmac_ui
import pytest
from cryptography.fernet import Fernet
from dotmac_kernel import deps, session_runtime, settings_crypto
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.capabilities import CapabilityCatalogue
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    email,
    extends,
    kind,
    link,
    moment,
    none,
    protection_sql,
    secret,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import block, module_manifest, resource
from dotmac_kernel.entitlements import grant_entitlement
from dotmac_kernel.host_app import MODULES_ATTR
from dotmac_kernel.middleware import tenant as tenant_middleware
from dotmac_kernel.models import Base
from dotmac_kernel.prerequisites import TENANT_SCOPE_CATALOG_V1
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplateRef,
    WebFacetMount,
)
from dotmac_staff_workspace import (
    install_workspace,
    list_page_handler,
    pages_module,
    record_page_handler,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, Session

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from tests.test_attach_modules_pg import (  # noqa: F401
    OwnPeople,
    _restore_process_catalogues,
    database,
)

_ALL = Use.LIST | Use.CREATE | Use.CHANGE


class State(StrEnum):
    DRAFT = "draft"
    CLOSED = "closed"


class Sheet(Record):
    __tablename__ = "zz_sheets"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_sheet",
        "Sheet",
        read="zz.sheet.read",
        change="zz.sheet.change",
        lifecycle=steps(
            "status",
            start="draft",
            actions=[
                action(
                    "close",
                    "Close",
                    right="zz.sheet.close",
                    from_states=["draft"],
                    to="closed",
                )
            ],
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    name: Mapped[str] = text("Name", 80, uses=_ALL)
    status: Mapped[State] = choice("Status", State, default=State.DRAFT, uses=Use.LIST)
    contact: Mapped[str | None] = email("Email", uses=_ALL)
    token_secret_sealed: Mapped[object] = secret(
        "Token", changed="access_changed", show="zz.sheet.show_token"
    )
    access_changed: Mapped[object] = moment("Access changed", uses=Use.LIST)


class SheetRow(Record):
    __tablename__ = "zz_sheet_rows"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_sheet_row",
        "Row",
        read="zz.row.read",
        change="zz.row.change",
        lifecycle=none("a line moves with its sheet"),
        sees=THROUGH_PARENT,
        parent="sheet",
        numbered=True,
    )
    sheet: Mapped[uuid.UUID] = link("zz_sheet", "Sheet", uses=_ALL)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    name: Mapped[str] = text("Item", 80, uses=_ALL)
    money: Mapped[str] = currency("Currency", uses=_ALL)
    price: Mapped[Decimal] = amount("Price", currency="money", uses=_ALL)


class SheetNote(Record):
    __tablename__ = "zz_sheet_notes"
    __table_args__: ClassVar = {"schema": "mod_zz"}
    __kind__ = kind(
        "zz_sheet_note",
        "Notes",
        read="zz.note.read",
        change="zz.note.change",
        lifecycle=none("part of the sheet"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="note",
        extends=extends("zz", "zz_sheet", prerequisite=TENANT_SCOPE_CATALOG_V1.name),
    )
    note: Mapped[str | None] = text("Note", 200, uses=_ALL)


_ROWS = resource(SheetRow)
_SHEET = resource(Sheet, lines=(_ROWS,))
_NOTES = block(SheetNote)
MODULE = module_manifest(
    _SHEET,
    _NOTES,
    code="zz",
    version="0.1.0",
    short_code="zz",
    migration_prefix="zz",
    core=False,
)

EVERY = (
    "staff_workspace.access",
    *(p.code for p in MODULE.permissions),
)
BASE = "/modules/admin"
TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')
POST_URL = re.compile(r'<form[^>]+action="([^"]+)"')


@pytest.fixture
def world(database, tmp_path, _restore_process_catalogues, monkeypatch):  # noqa: F811
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    for seam in (deps, tenant_middleware, session_runtime):
        monkeypatch.setattr(seam, "resolve_database_runtime", lambda: runtime)
    (tmp_path / "shell.html").write_text(
        '{% extends "base.html" %}{% block content %}'
        "{% block admin_content %}{% endblock %}{% endblock %}"
    )
    people = OwnPeople(database["app"])
    spec = ProductAssemblySpec(
        name="record_forms",
        modules=[MODULE, pages_module],
        prerequisite_bindings=ASSEMBLY_PREREQUISITE_BINDINGS,
        surface_selection=SELECT_ALL,
        api_documentation=environment_api_documentation_policy(),
        environment="test",
        ui_contract_version=dotmac_ui.UI_CONTRACT_VERSION,
        browser_capabilities=(BrowserCapabilityProvision("htmx", 2),),
        assembly_template_dir=tmp_path,
        packaged_template_dirs=(dotmac_ui.template_dir(),),
        packaged_static_dirs=(dotmac_ui.static_dir(),),
        stylesheets=(dotmac_ui.stylesheet_url(),),
        platform_surface_enabled=False,
        person_source=people,
        list_page_handler=list_page_handler,
        record_page_handler=record_page_handler,
        api_audiences=("staff",),
        web_facets=(
            WebFacetMount(
                code="staff_admin",
                url_prefix="/admin",
                shell=TemplateRef("shell.html"),  # nosec B604
                authentication_profile="host",
                accepted_audiences=("staff",),
                navigation_regions=(NavigationRegion("primary"),),
            ),
        ),
        authentication_profiles=(
            AuthenticationProfileBinding(
                code="host",
                provider=TENANT_COOKIE_AUTHENTICATION,
                session=BrowserSessionPolicy(cookie_name="app_session"),
                security_plane=BrowserSecurityPlane.TENANT,
            ),
        ),
    )
    host = FastAPI()
    attach_modules(host, spec)
    install_workspace(getattr(host.state, MODULES_ATTR))

    admin = create_engine(database["super"])
    tables = [t.__table__ for t in (Sheet, SheetRow, SheetNote)]
    with admin.begin() as connection:
        connection.execute(sql_text("CREATE SCHEMA mod_zz"))
    Base.metadata.create_all(admin, tables=tables)
    tenant = uuid.uuid4()
    rights = {
        "staff": EVERY,
        "reader": ("staff_workspace.access", "zz.sheet.read", "zz.row.read"),
    }
    with Session(admin) as db:
        for table in tables:
            for statement in protection_sql(table):
                db.execute(sql_text(statement))
        db.execute(sql_text("GRANT USAGE ON SCHEMA mod_zz TO app_user"))
        db.execute(
            sql_text(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                "IN SCHEMA mod_zz TO app_user"
            )
        )
        db.execute(
            sql_text(
                "INSERT INTO tenants (id, name, slug, is_active) "
                "VALUES (:id, 'alpha', 'alpha', true)"
            ),
            {"id": tenant},
        )
        catalogue = CapabilityCatalogue.from_manifests(spec.modules)
        for code in catalogue.codes():
            grant_entitlement(
                db,
                tenant_id=tenant,
                capability_code=code,
                catalogue=catalogue,
                source="test",
            )
        for name, codes in rights.items():
            db.execute(
                sql_text(
                    "INSERT INTO hostapp.people VALUES "
                    "(:s, :id, :t, :s, :codes, false)"
                ),
                {"s": name, "id": uuid.uuid4(), "t": tenant, "codes": ",".join(codes)},
            )
        db.commit()

    def client(session: str) -> TestClient:
        value = TestClient(
            host, base_url="http://alpha.localhost", follow_redirects=False
        )
        value.cookies.set("app_session", session)
        return value

    def rows(sql: str):
        with admin.connect() as connection:
            return connection.execute(sql_text(sql)).all()

    yield client, rows
    with admin.begin() as connection:
        connection.execute(sql_text("DROP SCHEMA mod_zz CASCADE"))
    admin.dispose()
    people.engine.dispose()
    runtime.engine.dispose()


def _post(client, address: str, data: dict[str, str]):
    page = client.get(address)
    assert page.status_code == 200, page.text
    url = POST_URL.search(page.text).group(1).replace("&amp;", "&")
    hidden = dict(
        re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', page.text)
    )
    hidden["csrf_token"] = TOKEN.search(page.text).group(1)
    return client.post(url, data={**hidden, **data})


def _line(number: int, item: str, price: str) -> dict[str, str]:
    start = f"line-zz_sheet_row-{number}-"
    return {f"{start}name": item, f"{start}money": "NGN", f"{start}price": price}


def _make(client, **more: str) -> None:
    made = _post(
        client,
        f"{BASE}/lists/zz.sheet/form/create",
        {"name": "Made up", **_line(0, "one", "2"), **_line(1, "two", "3"), **more},
    )
    assert made.status_code == 303, made.text


def _only(rows) -> str:
    return str(rows("SELECT id FROM mod_zz.zz_sheets")[0][0])


def test_lines_are_added_by_a_button_and_saved_with_the_record(world) -> None:
    client, rows = world
    staff = client("staff")
    drawn = _post(
        staff,
        f"{BASE}/lists/zz.sheet/form/create",
        {"name": "Made up", "_line": "add:zz_sheet_row"},
    )
    assert drawn.status_code == 200 and "line-zz_sheet_row-0-name" in drawn.text
    assert not rows("SELECT 1 FROM mod_zz.zz_sheets")
    _make(staff)
    assert rows("SELECT line, name FROM mod_zz.zz_sheet_rows ORDER BY line") == [
        (1, "one"),
        (2, "two"),
    ]
    page = staff.get(f"{BASE}/zz/zz-sheets/{_only(rows)}")
    assert "NGN 5" in page.text


def test_moved_lines_are_numbered_again_and_a_removed_one_is_kept_in_history(
    world,
) -> None:
    client, rows = world
    staff = client("staff")
    _make(staff)
    address = f"{BASE}/lists/zz.sheet/form/change/{_only(rows)}"
    stored = staff.get(address).text
    ids = re.findall(r'name="line-zz_sheet_row-\d-id" value="([^"]+)"', stored)
    versions = re.findall(
        r'name="line-zz_sheet_row-\d-version" value="([^"]+)"', stored
    )
    swapped = {
        "name": "Made up",
        **_line(0, "two", "3"),
        **_line(1, "one", "2"),
        "line-zz_sheet_row-0-id": ids[1],
        "line-zz_sheet_row-0-version": versions[1],
        "line-zz_sheet_row-1-id": ids[0],
        "line-zz_sheet_row-1-version": versions[0],
    }
    assert _post(staff, address, swapped).status_code == 303
    assert rows("SELECT name FROM mod_zz.zz_sheet_rows ORDER BY line") == [
        ("two",),
        ("one",),
    ]
    now = staff.get(address).text
    versions = re.findall(r'name="line-zz_sheet_row-\d-version" value="([^"]+)"', now)
    removed = {
        "name": "Made up",
        "line-zz_sheet_row-0-id": ids[1],
        "line-zz_sheet_row-0-version": versions[0],
        "line-zz_sheet_row-0-remove": "1",
    }
    assert _post(staff, address, removed).status_code == 303
    held = rows(
        "SELECT details->'held'->>'name' FROM audit_events "
        "WHERE action = 'zz.row.removed'"
    )
    assert held == [("two",)] or held == [("one",)]


def test_a_colleagues_block_save_is_not_overwritten(world) -> None:
    client, rows = world
    staff = client("staff")
    _make(staff, **{"block-zz_sheet_note-0-note": "first"})
    address = f"{BASE}/lists/zz.sheet/form/change/{_only(rows)}"
    old = staff.get(address)
    url = POST_URL.search(old.text).group(1).replace("&amp;", "&")
    hidden = dict(
        re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', old.text)
    )
    hidden["csrf_token"] = TOKEN.search(old.text).group(1)
    assert (
        _post(
            staff, address, {"name": "Made up", "block-zz_sheet_note-0-note": "second"}
        ).status_code
        == 303
    )
    late = staff.post(
        url,
        data={**hidden, "name": "Made up", "block-zz_sheet_note-0-note": "late"},
    )
    assert late.status_code == 409
    assert rows("SELECT note FROM mod_zz.zz_sheet_notes") == [("second",)]


def test_a_step_is_named_with_why_only_to_who_may_do_it(world) -> None:
    client, rows = world
    staff, reader = client("staff"), client("reader")
    _make(staff)
    page = f"{BASE}/zz/zz-sheets/{_only(rows)}"
    assert "Close" not in reader.get(page).text
    closed = _post(
        staff,
        f"{BASE}/lists/zz.sheet/actions/close/{_only(rows)}",
        {},
    )
    assert closed.status_code == 303, closed.text
    again = staff.get(page).text
    assert "data-blocked" in again


def test_an_email_is_stored_in_one_form(world) -> None:
    client, rows = world
    _make(client("staff"), contact="  Someone@Example.COM ")
    assert rows("SELECT contact FROM mod_zz.zz_sheets") == [("someone@example.com",)]


def test_a_password_is_never_drawn_and_showing_it_is_recorded(world) -> None:
    client, rows = world
    staff, reader = client("staff"), client("reader")
    _make(staff)
    own = _only(rows)
    address = f"{BASE}/lists/zz.sheet/secret/{own}/token_secret_sealed"
    value = "made-up-value-4711"
    assert _post(staff, address, {"value": value}).status_code == 303
    stored = rows("SELECT token_secret_sealed FROM mod_zz.zz_sheets")[0][0]
    assert stored.startswith("enc:") and value not in stored
    assert value not in staff.get(f"{BASE}/zz/zz-sheets/{own}").text
    assert _post(staff, address, {"value": ""}).status_code == 303
    assert rows("SELECT token_secret_sealed FROM mod_zz.zz_sheets")[0][0] == stored
    assert reader.get(address).status_code == 404

    page = staff.get(address)
    show = POST_URL.findall(page.text)[-1].replace("&amp;", "&")
    shown = staff.post(show, data={"csrf_token": TOKEN.search(page.text).group(1)})
    assert value in shown.text
    assert shown.headers["cache-control"].startswith("no-store")
    assert rows(
        "SELECT 1 FROM audit_events WHERE details->>'action' = "
        "'show_token_secret_sealed'"
    )
    assert not rows(
        f"SELECT 1 FROM audit_events WHERE details::text LIKE '%{value}%'"  # noqa: S608
    )


def test_the_list_says_set_or_not_and_clearing_is_its_own_action(world) -> None:
    client, rows = world
    staff = client("staff")
    _make(staff)
    own = _only(rows)
    address = f"{BASE}/lists/zz.sheet/secret/{own}/token_secret_sealed"
    assert "Not set" in staff.get(f"{BASE}/zz/zz-sheets").text
    assert _post(staff, address, {"value": "made-up-value-4712"}).status_code == 303
    listed = staff.get(f"{BASE}/zz/zz-sheets").text
    assert re.search(r">\s*Set\s*<", listed) and "made-up-value" not in listed
    assert _post(staff, address, {"clear": "1"}).status_code == 303
    assert rows("SELECT token_secret_sealed FROM mod_zz.zz_sheets") == [(None,)]
    assert rows(
        "SELECT details->>'field' FROM audit_events "
        "WHERE action = 'zz.sheet.secret_cleared'"
    ) == [("token_secret_sealed",)]
