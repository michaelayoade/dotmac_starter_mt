# ruff: noqa: E501
"""One declaration, ``list_of``, proven through the shared pages (PostgreSQL).

A made-up module declares its data with ``query_dataset`` and its list with
``list_of``; it writes no reader, no column catalogue and no list handler.
"""

from __future__ import annotations

import re
import secrets
import sys
import uuid
from dataclasses import replace

import dotmac_ui
import pytest
from dotmac_kernel import dataset_query, deps, list_of, session_runtime
from dotmac_kernel.api_documentation import environment_api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.capabilities import CapabilityCatalogue
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import ContributionError, ContributionRegistry
from dotmac_kernel.dataset_query import (
    asc,
    equals,
    field,
    query_dataset,
    related,
    search,
    through,
)
from dotmac_kernel.datasets import ColumnType, Dataset, SourceColumn
from dotmac_kernel.entitlements import grant_entitlement
from dotmac_kernel.host_app import MODULES_ATTR
from dotmac_kernel.lists import FilterSpec, ListSpecError, TabSpec, figure, list_slot
from dotmac_kernel.middleware import tenant as tenant_middleware
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_kernel.web_deps import TENANT_COOKIE_AUTHENTICATION
from dotmac_kernel.web_surfaces import (
    AuthenticationProfileBinding,
    BrowserCapabilityProvision,
    BrowserSecurityPlane,
    BrowserSessionPolicy,
    NavigationRegion,
    TemplatePackage,
    TemplateRef,
    WebFacetMount,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import WordingError, WordingRegistry
from dotmac_staff_workspace import install_workspace, list_page_handler, pages_module
from dotmac_staff_workspace.list_runtime import list_definition
from dotmac_staff_workspace.list_view import tabs_for
from dotmac_staff_workspace.web import template_dir
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import Engine, ForeignKey, Index, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from tests.test_attach_modules_pg import (  # noqa: F401
    OwnPeople,
    _restore_process_catalogues,
    database,
)
from tests.test_staff_workspace_lists_pg import headings


class _Base(DeclarativeBase):
    pass


class Thing(_Base):
    __tablename__ = "list_things"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID]
    name: Mapped[str]
    kind: Mapped[str]
    amount: Mapped[int]
    margin: Mapped[int]


class Group(_Base):
    __tablename__ = "list_groups"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID]
    name: Mapped[str]


class Mark(_Base):
    __tablename__ = "list_marks"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID]
    thing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("list_things.id"))
    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("list_groups.id"))


KINDS = (("a", T("things.kind.a", "Alpha")), ("b", T("things.kind.b", "Beta")))


def _field(name: str, expression, label: str, *type_, **options):
    return field(
        name, expression, label, *type_, label_id=f"things.f.{name}", **options
    )


GROUPS = query_dataset(
    code="things.groups",
    label="Groups",
    permission="things.margin",
    model=Group,
    organisation=Group.tenant_id,
    key="id",
    every_reader_sees_all=True,
    order=(asc("name"),),
    fields=(_field("id", Group.id, "Id"), _field("name", Group.name, "Group")),
)
THINGS = query_dataset(
    code="things.all",
    label="Things",
    permission="things.read",
    export_permission="things.export",
    model=Thing,
    organisation=Thing.tenant_id,
    key="id",
    every_reader_sees_all=True,
    order=(asc("name"),),
    fields=(
        _field("id", Thing.id, "Id"),
        _field("name", Thing.name, "Name"),
        _field("kind", Thing.kind, "Kind", ColumnType.CHOICE, choices=KINDS),
        _field("amount", Thing.amount, "Amount", ColumnType.INTEGER),
        _field(
            "margin",
            Thing.margin,
            "Margin",
            ColumnType.INTEGER,
            permission="things.margin",
            private=False,
        ),
    ),
    filters=(
        search("search", "name"),
        equals("kind"),
    ),
)
DECLARED = list_of.list_of(
    THINGS,
    title=T("things.title", "Things"),
    route="things",
    columns=("name", "kind", "amount", "margin"),
    sortable=("amount", "margin"),
    link="/things/{id}",
    filters=("kind",),
    tabs=("kind",),
    file_columns=("name", "kind", "margin"),
    export_permission="things.export",
    unindexed_rows=10_000,
    cards=(
        figure(label=T("things.card.all", "Things counted")),
        figure(label=T("things.card.beta", "Beta things"), filters={"kind": "b"}),
        figure(label=T("things.card.margin", "Margin total"), total="margin"),
    ),
)


#: A second list, with a filter picked from other records.
MARKED = query_dataset(
    code="things.marked",
    label="Marked things",
    permission="things.read",
    export_permission="things.export",
    model=Thing,
    organisation=Thing.tenant_id,
    key="id",
    every_reader_sees_all=True,
    order=(asc("name"),),
    fields=(_field("id", Thing.id, "Id"), _field("name", Thing.name, "Name")),
    filters=(
        search("search", "name"),
        related(
            "mark",
            through(
                Thing.id,
                Mark.thing_id,
                organisation=Mark.tenant_id,
                permission="things.margin",
            ),
            end=Mark.group_id,
            record="things.groups",
        ),
    ),
)
DECLARED_MARKED = list_of.list_of(
    MARKED,
    title=T("things.marked", "Marked things"),
    route="marked",
    columns=("name",),
    filters=(FilterSpec("mark", T("things.f.mark", "Mark")),),
    export_permission="things.export",
    unindexed_rows=10_000,
)


def _router() -> APIRouter:
    router = APIRouter(tags=["web"])
    list_slot(
        router, "things.all", name="things", path="/things", permission="things.read"
    )
    list_slot(
        router,
        "things.marked",
        name="marked",
        path="/marked",
        permission="things.read",
    )
    return router


MODULE = ModuleManifest(
    code="things",
    version="0.1.0",
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(_router(),),
            templates=TemplatePackage(namespace="things", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            pages=(
                WebPage("things", T("things.page", "Things")),
                WebPage("marked", T("things.marked.page", "Marked things")),
            ),
        ),
    ),
    permissions=[
        PermissionSpec(f"things.{name}", name) for name in ("read", "export", "margin")
    ],
    datasets=(THINGS, GROUPS, MARKED),
    column_catalogues=(DECLARED.catalogue, DECLARED_MARKED.catalogue),
    lists=(DECLARED.spec, DECLARED_MARKED.spec),
    core=False,
)

BASE = ("staff_workspace.access", "things.read", "things.export")
ROWS = 60
PAGE = "/modules/admin/things"
EXPORT = "/modules/admin/lists/things.all/export"


@pytest.fixture
def client(database, tmp_path, _restore_process_catalogues, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    runtime = DatabaseRuntime.from_urls(database_url=database["app"])
    for seam in (deps, tenant_middleware, session_runtime):
        monkeypatch.setattr(seam, "resolve_database_runtime", lambda: runtime)
    (tmp_path / "shell.html").write_text(
        '{% extends "base.html" %}{% block content %}'
        "{% block admin_content %}{% endblock %}{% endblock %}"
    )
    people = OwnPeople(database["app"])
    spec = ProductAssemblySpec(
        name="declared_list_host",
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
    tenants = {slug: uuid.uuid4() for slug in ("alpha", "beta")}
    with Session(admin) as db:
        for slug, tenant_id in tenants.items():
            db.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, :slug, :slug, true)"
                ),
                {"id": tenant_id, "slug": slug},
            )
        catalogue = CapabilityCatalogue.from_manifests(spec.modules)
        for code in catalogue.codes():
            grant_entitlement(
                db,
                tenant_id=tenants["alpha"],
                capability_code=code,
                catalogue=catalogue,
                source="test",
            )
        for name, codes in (("plain", BASE), ("full", (*BASE, "things.margin"))):
            db.execute(
                text(
                    "INSERT INTO hostapp.people VALUES "
                    "(:s, :id, :t, :s, :codes, false)"
                ),
                {
                    "s": name,
                    "id": uuid.uuid4(),
                    "t": tenants["alpha"],
                    "codes": ",".join(codes),
                },
            )
        for statement in (
            "CREATE TABLE list_things (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
            "name text NOT NULL, kind text NOT NULL, amount int NOT NULL, margin int NOT NULL)",
            "ALTER TABLE list_things ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY things_tenant ON list_things USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)",
            "GRANT SELECT ON list_things TO app_user",
            "CREATE TABLE list_groups (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
            "name text NOT NULL)",
            "ALTER TABLE list_groups ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY groups_tenant ON list_groups USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)",
            "GRANT SELECT ON list_groups TO app_user",
            "CREATE TABLE list_marks (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, "
            "thing_id uuid NOT NULL REFERENCES list_things, "
            "group_id uuid NOT NULL REFERENCES list_groups)",
            "ALTER TABLE list_marks ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY marks_tenant ON list_marks USING (tenant_id = "
            "nullif(current_setting('app.current_tenant', true), '')::uuid)",
            "GRANT SELECT ON list_marks TO app_user",
        ):
            db.execute(text(statement))
        for slug, count in (("alpha", ROWS), ("beta", 3)):
            for n in range(count):
                db.add(
                    Thing(
                        tenant_id=tenants[slug],
                        name=f"{slug}-{n:02d}",
                        kind="a" if n % 3 else "b",
                        amount=n % 4,  # ties on every page
                        margin=1000 + n,
                    )
                )
        db.commit()

    def as_(who: str) -> TestClient:
        value = TestClient(
            host, base_url="http://alpha.localhost", follow_redirects=False
        )
        value.cookies.set("app_session", who)
        return value

    yield as_
    admin.dispose()
    people.engine.dispose()
    runtime.engine.dispose()


def _names(html: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r">\s*((?:alpha|beta)-\d\d)\s*<", html)))


def test_pages_by_number_end_on_the_key_so_every_row_comes_once(client) -> None:
    person = client("plain")
    for asked in ("", "&sort=amount&dir=desc"):
        seen: list[str] = []
        for number in (1, 2, 3):
            page = person.get(f"{PAGE}?page={number}{asked}")
            assert page.status_code == 200, page.text[:500]
            seen += _names(page.text)
        assert sorted(seen) == [f"alpha-{n:02d}" for n in range(ROWS)], asked
        if asked:
            amounts = [int(name[-2:]) % 4 for name in seen]
            assert amounts == sorted(amounts, reverse=True)
        else:
            assert seen == sorted(seen)


def test_a_column_without_the_right_is_left_out_on_page_and_in_the_file(
    client,
) -> None:
    plain, full = client("plain"), client("full")
    page = plain.get(PAGE).text
    assert "Margin" not in headings(page) and "1000" not in page
    assert "Margin" in headings(full.get(PAGE).text)
    file = plain.get(EXPORT).text.splitlines()
    assert "Margin" not in file[0] and len(file) == ROWS + 1
    assert "Margin" in full.get(EXPORT).text.splitlines()[0]
    # nor can the hidden column order the rows
    assert _names(plain.get(f"{PAGE}?sort=margin&dir=desc").text)[0] == "alpha-00"
    assert _names(full.get(f"{PAGE}?sort=margin&dir=desc").text)[0] == "alpha-59"


def test_search_filter_words_and_links_come_from_the_declaration(client) -> None:
    person = client("plain")
    found = person.get(f"{PAGE}?search=alpha-1&kind=b")
    assert _names(found.text) == ["alpha-12", "alpha-15", "alpha-18"]
    assert "Beta" in found.text
    assert re.search(r'href="/things/[0-9a-f-]{36}[?"]', found.text)
    file = person.get(f"{EXPORT}?search=alpha-1&kind=b").text.splitlines()
    assert len(file) == 4


def test_every_read_asks_for_its_fields_in_one_place(client, monkeypatch) -> None:
    asked: list[str] = []
    real = list_of.dataset_for

    def recording(ctx, code):
        asked.append(code)
        return real(ctx, code)

    monkeypatch.setattr(list_of, "dataset_for", recording)
    client("plain").get(PAGE)
    assert len(asked) >= 2  # the count and the page
    asked.clear()
    client("plain").get(EXPORT)
    assert asked


def _manifest_of(data) -> ModuleManifest:
    return ModuleManifest(code="things", version="0.1.0", datasets=(data,), core=False)


@pytest.mark.parametrize("where", ["field", "filter"])
def test_a_name_reserved_for_peoples_own_fields_is_refused(where: str) -> None:
    name = "own_region"
    with pytest.raises(ValueError, match="reserved"):
        query_dataset(
            code="things.all",
            label="Things",
            permission="things.read",
            model=Thing,
            organisation=Thing.tenant_id,
            key="id",
            every_reader_sees_all=True,
            fields=(
                field("id", Thing.id),
                *((field(name, Thing.name),) if where == "field" else ()),
            ),
            filters=(equals(name, "id"),) if where == "filter" else (),
        )
    written_by_hand = Dataset(
        code="things.hand",
        label="Hand",
        columns=(SourceColumn(name),),
        permission="things.read",
        reader=THINGS.reader,
    )
    with pytest.raises(ContributionError, match="reserved"):
        ContributionRegistry([_manifest_of(written_by_hand)])


@pytest.mark.parametrize(
    ("wrong", "words"),
    [
        ({"columns": ()}, "at least one"),
        ({"columns": ("name", "nothing")}, "not fields"),
        ({"sortable": ("amount",), "columns": ("name",)}, "not among its columns"),
        ({"filters": ("search",)}, "not a filter"),
        (
            {"filters": (FilterSpec("kind", T("x.y", "K"), permission="x.y"),)},
            "another right",
        ),
    ],
)
def test_a_declaration_that_does_not_fit_its_data_is_refused(wrong, words) -> None:
    asked = {"title": T("things.t", "T"), "route": "things", "columns": ("name",)}
    with pytest.raises(ListSpecError, match=words):
        list_of.list_of(THINGS, **{**asked, **wrong})


def test_data_with_a_hand_written_reader_is_refused() -> None:
    class Reader:
        def count(self, db, scope, query): ...
        def page(self, db, scope, query): ...

    data = Dataset(
        code="things.hand",
        label="Hand",
        columns=(SourceColumn("id"),),
        permission="things.read",
        reader=Reader(),
        key="id",
        order=("id",),
    )
    with pytest.raises(ListSpecError, match="query_dataset"):
        list_of.list_of(data, title=T("x.y", "T"), route="x", columns=("id",))


def test_every_numbered_page_orders_on_the_key_last(client) -> None:
    said: list[str] = []

    def heard(conn, cursor, statement, *rest) -> None:
        if "list_things" in statement and "ORDER BY" in statement:
            said.append(" ".join(statement.split()))

    event.listen(Engine, "before_cursor_execute", heard)
    try:
        client("plain").get(f"{PAGE}?sort=amount")
        client("plain").get(PAGE)
        client("plain").get(EXPORT)
    finally:
        event.remove(Engine, "before_cursor_execute", heard)
    assert len(said) >= 3
    for statement in said:
        order = statement.split("ORDER BY ")[1].split(" LIMIT ")[0]
        assert order.split(", ")[-1] == "list_things.id ASC NULLS LAST", statement


def test_a_field_the_data_gains_is_offered_without_a_new_start(
    client, monkeypatch
) -> None:
    """What fields people make will rely on: columns, filter controls, rows,
    the saved column choice and the file all ask per request."""
    person = client("plain")
    assert "Note" not in headings(person.get(PAGE).text)
    monkeypatch.setattr(dataset_query, "refuse_reserved_names", lambda *a: None)
    gained = query_dataset(
        code="things.all",
        label="Things",
        permission="things.read",
        export_permission="things.export",
        model=Thing,
        organisation=Thing.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(
            _field("id", Thing.id, "Id"),
            _field("name", Thing.name, "Name"),
            _field("kind", Thing.kind, "Kind", ColumnType.CHOICE, choices=KINDS),
            _field("amount", Thing.amount, "Amount", ColumnType.INTEGER),
            _field(
                "margin",
                Thing.margin,
                "Margin",
                ColumnType.INTEGER,
                permission="things.margin",
                private=False,
            ),
            _field("own_note", Thing.name, "Note"),
        ),
        filters=(search("search", "name"), equals("kind"), equals("own_note")),
    )
    monkeypatch.setattr(list_of, "dataset_for", lambda ctx, code: gained)

    page = person.get(PAGE).text
    assert 'name="own_note"' in page
    assert "Note" not in headings(page)  # offered, not chosen
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    saved = person.post(
        "/modules/admin/lists/things.all/columns",
        data={"csrf_token": token, "columns": ["name", "own_note"], "save": "1"},
    )
    assert saved.status_code == 303, saved.text
    assert "Note" in headings(person.get(PAGE).text)
    assert _names(person.get(f"{PAGE}?own_note=alpha-07").text) == ["alpha-07"]
    file = person.get(EXPORT).text.splitlines()
    assert "Note" in file[0]


def _declare(model, **more):
    data = query_dataset(
        code="things.all",
        label="Things",
        permission="things.read",
        model=model,
        organisation=model.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(
            _field("id", model.id, "Id"),
            _field("name", model.name, "Name"),
            _field("kind", model.kind, "Kind", ColumnType.CHOICE, choices=KINDS),
        ),
        filters=(equals("kind"),),
    )
    return list_of.list_of(
        data,
        title=T("things.t", "T"),
        route="things",
        columns=("name", "kind"),
        filters=("kind",),
        **more,
    )


def test_a_list_without_an_index_states_how_many_rows_it_is_good_for() -> None:
    with pytest.raises(ListSpecError, match="no index") as refused:
        _declare(Thing)
    assert "['kind', 'name']" in str(refused.value)
    _declare(Thing, unindexed_rows=500)


class Indexed(_Base):
    __tablename__ = "list_indexed"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    name: Mapped[str]
    kind: Mapped[str]
    __table_args__ = (
        Index("ix_indexed_name", "tenant_id", "name", "id"),
        Index("ix_indexed_kind", "kind", postgresql_where=text("kind = 'a'")),
    )


def test_an_index_after_the_organisation_serves_and_a_partial_one_does_not() -> None:
    with pytest.raises(ListSpecError, match=r"no index .*\['kind'\]"):
        _declare(Indexed)
    Index("ix_indexed_kind_all", Indexed.tenant_id, Indexed.kind)
    _declare(Indexed)


def test_only_the_start_takes_a_column_of_peoples_it_does_not_know_yet() -> None:
    start = WordingRegistry.from_manifests([MODULE])
    choice = {"columns": ["name", "own_note"]}
    # the saved setting is checked against the start's declaration
    assert start.validate_columns("things.all", choice)["columns"] == choice["columns"]
    request = start.with_catalogue(DECLARED.catalogue)
    with pytest.raises(WordingError, match="unknown"):
        request.validate_columns("things.all", choice)
    with pytest.raises(WordingError, match="unknown"):
        start.validate_columns("things.all", {"columns": ["name", "nothing"]})


def _tabs(html: str) -> dict[str, int]:
    found = re.findall(
        r'<span>([^<]+)</span> <span class="dmui-tabs__count">(\d+)</span>', html
    )
    return {label: int(count) for label, count in found}


def test_tabs_follow_the_choices_and_their_counts_follow_search(client) -> None:
    person = client("plain")
    assert _tabs(person.get(PAGE).text) == {"All": 60, "Alpha": 40, "Beta": 20}
    beta = person.get(f"{PAGE}?kind=b&search=alpha-1").text
    assert _tabs(beta) == {"All": 10, "Alpha": 7, "Beta": 3}
    assert _names(beta) == ["alpha-12", "alpha-15", "alpha-18"]
    # a tab keeps the search
    assert re.search(r'href="[^"]*search=alpha-1[^"]*kind=a', beta) or re.search(
        r'href="[^"]*kind=a[^"]*search=alpha-1', beta
    )
    # a tab with no rows is left out, unless it is the one open
    assert _tabs(person.get(f"{PAGE}?search=alpha-00").text) == {"All": 1, "Beta": 1}
    assert _tabs(person.get(f"{PAGE}?search=alpha-00&kind=a").text) == {
        "All": 1,
        "Alpha": 0,
        "Beta": 1,
    }


def test_one_statement_reads_every_tab_count(client) -> None:
    seen: list[str] = []

    def note(conn, cursor, statement, *a) -> None:
        if "list_things" in statement:
            seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        client("plain").get(PAGE)
    finally:
        event.remove(Engine, "before_cursor_execute", note)
    # one for every tab, one for every count card
    assert len([s for s in seen if "FILTER (WHERE" in s]) == 2
    assert len(seen) == 4  # the total, the page, the tabs, the cards


def test_the_file_is_the_tab_and_the_filters_as_csv_or_excel(client) -> None:
    person = client("full")
    page = person.get(f"{PAGE}?kind=b&search=alpha-1").text
    links = [
        link.replace("&amp;", "&")
        for link in re.findall(r'href="([^"]*/export[^"]*format=[^"]*)"', page)
    ]
    assert [link.rsplit("=", 1)[1] for link in links] == ["csv", "xlsx"]
    lines = person.get(links[0]).text.lstrip("\ufeff").splitlines()
    assert lines[0].split(",") == ["Name", "Kind", "Margin"]  # the file's columns
    assert [line.split(",")[0] for line in lines[1:]] == [
        "alpha-12",
        "alpha-15",
        "alpha-18",
    ]
    excel = person.get(links[1])
    assert excel.status_code == 200 and excel.content.startswith(b"PK")
    # without the right, the column is in neither
    plain = client("plain").get(links[0]).text.lstrip("\ufeff").splitlines()
    assert plain[0].split(",") == ["Name", "Kind"]


def test_a_saved_choice_of_columns_replaces_the_files_own(client) -> None:
    person = client("plain")
    token = re.search(r'name="csrf_token" value="([^"]+)"', person.get(PAGE).text)
    person.post(
        "/modules/admin/lists/things.all/columns",
        data={
            "csrf_token": token.group(1),
            "columns": ["name", "amount"],
            "save": "1",
        },
    )
    head = person.get(EXPORT).text.lstrip("\ufeff").splitlines()[0]
    assert head.split(",") == ["Name", "Amount"]


def test_chosen_rows_are_exported_and_every_one_has_to_count(client) -> None:
    person = client("plain")
    page = person.get(f"{PAGE}?kind=b").text
    assert f'formaction="{EXPORT}"' in page
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    ids = re.findall(r'name="ids" value="([^"]+)"', page)

    def post(chosen, query="kind=b", **more):
        return person.post(
            EXPORT,
            data={
                "csrf_token": token,
                "ids": chosen,
                "query": query,
                "format": "csv",
                **more,
            },
        )

    made = post(ids[:2])
    assert made.status_code == 200, made.text[:300]
    assert len(made.text.splitlines()) == 3
    everything = post([], select="all")
    assert len(everything.text.splitlines()) == 21
    assert post([]).status_code == 400
    # a row outside the list and an id of nothing give the same answer
    other = re.findall(r'name="ids" value="([^"]+)"', person.get(f"{PAGE}?kind=a").text)
    for stray in (other[0], str(uuid.uuid4())):
        refused = post([ids[0], stray])
        assert refused.status_code == 400 and "cannot be exported" in refused.text
    assert post(["not-an-id"]).status_code == 400


def test_tabs_past_the_shown_number_stand_under_more_but_the_open_one() -> None:
    spec = replace(DECLARED.spec, tabs_shown=1)
    definition = list_definition(spec, DECLARED.catalogue, lambda w: w.default)
    query = definition.build_query(search=None, filters={"kind": "b"})
    tabs = tabs_for(spec, query, definition, "/x", lambda w: w.default, lambda q: 1)
    assert [(t.label, t.more) for t in tabs] == [
        ("All", False),
        ("Alpha", True),
        ("Beta", False),
    ]
    drawn = Environment(
        loader=FileSystemLoader(dotmac_ui.template_dir()), autoescape=True
    ).from_string(
        '{% from "dotmac_ui/components/list_tabs.html" import list_tabs %}'
        "{{ list_tabs(tabs) }}"
    )
    html = drawn.render(tabs=tabs)
    assert '<details class="dmui-more">' in html and html.index("Alpha") > html.index(
        "<details"
    )


def test_a_private_field_is_in_the_file_only_when_the_person_picked_it(
    client, monkeypatch
) -> None:
    person = client("full")
    token = re.search(r'name="csrf_token" value="([^"]+)"', person.get(PAGE).text)
    guarded = query_dataset(
        code="things.all",
        label="Things",
        permission="things.read",
        export_permission="things.export",
        model=Thing,
        organisation=Thing.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(
            _field("id", Thing.id, "Id", private=True),
            _field("name", Thing.name, "Name"),
            _field(
                "kind",
                Thing.kind,
                "Kind",
                ColumnType.CHOICE,
                choices=KINDS,
            ),
            _field("amount", Thing.amount, "Amount", ColumnType.INTEGER),
            _field(
                "margin",
                Thing.margin,
                "Margin",
                ColumnType.INTEGER,
                permission="things.margin",
                private=True,
            ),
        ),
        filters=(search("search", "name"), equals("kind")),
    )
    monkeypatch.setattr(list_of, "dataset_for", lambda ctx, code: guarded)

    def head() -> list[str]:
        return person.get(EXPORT).text.lstrip("\ufeff").splitlines()[0].split(",")

    assert head() == ["Name", "Kind"]
    person.post(
        "/modules/admin/lists/things.all/columns",
        data={
            "csrf_token": token.group(1),
            "columns": ["name", "margin"],
            "save": "1",
        },
    )
    assert head() == ["Name", "Margin"]


@pytest.fixture
def opening(monkeypatch):
    """The same list, opening on its "Alpha" tab."""
    declared = list_of.list_of(
        THINGS,
        title=T("things.title", "Things"),
        route="things",
        columns=("name", "kind", "amount", "margin"),
        sortable=("amount", "margin"),
        link="/things/{id}",
        filters=("kind",),
        tabs=(
            TabSpec("kind_a", KINDS[0][1], {"kind": "a"}, opens=True),
            TabSpec("kind_b", KINDS[1][1], {"kind": "b"}),
        ),
        file_columns=("name", "kind", "margin"),
        export_permission="things.export",
        unindexed_rows=10_000,
    )
    module = replace(
        MODULE,
        lists=(declared.spec, DECLARED_MARKED.spec),
        column_catalogues=(declared.catalogue, DECLARED_MARKED.catalogue),
    )
    monkeypatch.setattr(sys.modules[__name__], "MODULE", module)


def test_the_plain_address_opens_the_tab_and_all_has_its_own(opening, client) -> None:
    person = client("full")

    def read(address: str) -> tuple[str, set[int]]:
        page = person.get(address).text
        return page, {int(name[-2:]) % 3 == 0 for name in _names(page)}

    for address in (PAGE, f"{PAGE}?sort=name"):
        page, betas = read(address)
        assert betas == {False}, address  # Alpha only
        assert _tabs(page) == {"All": 60, "Alpha": 40, "Beta": 20}
    for address in (f"{PAGE}?tab=all", f"{PAGE}?kind=&search=alpha"):
        page, betas = read(address)
        assert betas == {False, True}, address
        # its links say so again, or they would open the tab
        sorts = re.findall(r'href="([^"]*sort=amount[^"]*)"', page)
        assert sorts and all("tab=all" in link for link in sorts), (address, sorts)
    all_tab = re.search(r'href="([^"]*)"[^>]*>\s*<span>All</span>', read(PAGE)[0])
    assert all_tab and "tab=all" in all_tab[1] and "kind=" not in all_tab[1]

    def rows(address: str) -> int:
        return len(person.get(address).text.splitlines()) - 1

    assert rows(f"{EXPORT}?format=csv") == 40
    assert rows(f"{EXPORT}?format=csv&tab=all") == 60
    assert rows(f"{EXPORT}?format=csv&kind=b") == 20


@pytest.mark.parametrize(
    "tabs",
    [
        lambda all_, a, b: (all_, replace(a, opens=True), replace(b, opens=True)),
        lambda all_, a, b: (replace(all_, opens=True), a, b),
        lambda all_, a, b: (replace(a, opens=True), b),
    ],
    ids=["two", "without-filters", "no-all"],
)
def test_a_list_opens_on_one_tab_with_filters_beside_all(tabs) -> None:
    with pytest.raises(ListSpecError, match="opens on one tab"):
        replace(DECLARED.spec, tabs=tabs(*DECLARED.spec.tabs))


def _cards(html: str) -> dict[str, tuple[str, str]]:
    """Label to value and link."""
    found = {}
    for card in re.findall(r'<article class="dmui-figure.*?</article>', html, re.S):
        label = re.search(r"<h3[^>]*>(.*?)</h3>", card, re.S).group(1)
        link = re.search(r'href="([^"]*)"', label)
        value = re.search(r'dmui-figure__value">([^<]*)<', card)
        found[re.sub(r"<[^>]*>", "", label).strip()] = (
            value.group(1) if value else "",
            link.group(1).replace("&amp;", "&") if link else "",
        )
    return found


def test_cards_follow_the_tab_and_the_search_and_open_their_records(client) -> None:
    person = client("plain")
    cards = _cards(person.get(PAGE).text)
    assert {k: v for k, (v, _) in cards.items()} == {
        "Things counted": "60",
        "Beta things": "20",
    }  # no margin card without the right, and no zero for it
    assert cards["Things counted"][1] == ""
    opened = person.get(cards["Beta things"][1])
    assert opened.status_code == 200 and len(_names(opened.text)) == 20
    narrowed = _cards(person.get(f"{PAGE}?kind=a&search=alpha-1").text)
    assert narrowed["Things counted"][0] == "7"
    assert narrowed["Beta things"] == ("0", "")  # no address says both
    assert (
        "search=alpha-1"
        in _cards(person.get(f"{PAGE}?search=alpha-1").text)["Beta things"][1]
    )
    full = _cards(client("full").get(PAGE).text)
    assert full["Margin total"][0] == f"{sum(1000 + n for n in range(ROWS)):,}"


def test_on_a_phone_every_value_has_its_columns_name(client) -> None:
    """Rows are cards there and the headings are gone. The first column names the
    row and is not labelled; a status badge is drawn without one."""
    page = client("full").get(PAGE).text
    row = next(
        r for r in re.findall(r"<tr[^>]*>.*?</tr>", page, re.S) if "alpha-00" in r
    )
    cells = re.findall(r"<td([^>]*)>(.*?)</td>", row, re.S)
    named = {}
    for attributes, body in cells:
        label = re.search(r'data-label="([^"]*)"', attributes)
        words = " ".join(re.sub(r"<[^>]*>", " ", body).split())
        named[words.split(" ")[0] if words else ""] = label.group(1) if label else ""
    assert named["0"] == "Amount"
    assert named["1000"] == "Margin"
    assert named["alpha-00"] == ""
    assert named["Beta"] == "Kind"  # a choice drawn as words, not a badge


CHOICES = "/modules/admin/lists/things.marked/choices/mark"
MARKED_PAGE = "/modules/admin/marked"
GONE = "This filter is no longer available"


def test_the_choices_road_asks_the_filters_right_and_escapes(
    client,
    database,  # noqa: F811
) -> None:
    admin = create_engine(database["super"])
    with admin.begin() as db:
        db.execute(
            text(
                "INSERT INTO list_groups (id, tenant_id, name) "
                "SELECT gen_random_uuid(), tenant_id, '<b>' || name "
                "FROM list_things WHERE name = 'alpha-07'"
            )
        )
    admin.dispose()
    found = client("full").get(f"{CHOICES}?q=ALPHA-07")
    assert found.status_code == 200
    assert "&lt;b&gt;alpha-07</option>" in found.text and "<b>" not in found.text
    assert client("plain").get(f"{CHOICES}?q=alpha").status_code == 404
    assert client("full").get(f"{CHOICES}x").status_code == 404
    assert client("full").get(f"{CHOICES}?q=%00").status_code == 404


@pytest.mark.parametrize(
    ("who", "where", "asked"),
    [
        ("plain", MARKED_PAGE, f"mark={uuid.uuid4()}"),
        ("full", MARKED_PAGE, f"mark={uuid.uuid4()}"),
        ("full", PAGE, "kind=zzz"),
    ],
    ids=["hidden-filter", "unknown-record", "unknown-value"],
)
def test_a_filter_that_was_dropped_is_said_and_nothing_is_shown(
    client, who: str, where: str, asked: str
) -> None:
    page = client(who).get(f"{where}?{asked}&search=alpha")
    assert page.status_code == 200
    assert GONE in page.text and "Clear filters" in page.text
    assert not _names(page.text) and not _cards(page.text) and not _tabs(page.text)
    assert "/export?" not in page.text
    whole = client(who).get(f"{where}?search=alpha&utm_source=mail").text
    assert GONE not in whole and _names(whole)


def test_a_card_that_cannot_be_read_says_so(client, monkeypatch) -> None:
    def broken(*args, **more):
        raise RuntimeError("no answer")

    for name in ("figure", "card_counts"):
        monkeypatch.setattr(list_of._DatasetList, name, broken, raising=False)
    page = client("full").get(PAGE)
    assert page.status_code == 200 and _names(page.text)
    assert {value for value, _ in _cards(page.text).values()} == {""}
    assert page.text.count('data-figure-state="unavailable"') == 3


@pytest.mark.parametrize("where", [PAGE, MARKED_PAGE], ids=["value", "filter"])
def test_nothing_on_a_dropped_filter_page_leads_to_the_whole_list(
    client, where: str
) -> None:
    """Only "Clear filters" does, on purpose."""
    asked = "kind=zzz" if where == PAGE else f"mark={uuid.uuid4()}"
    page = client("full").get(f"{where}?{asked}&select=all&peek=x&view=table").text
    links = re.findall(r'(?:href|action)="([^"]*)"', page)
    assert [link for link in links if link.startswith(where)] == [where]
    assert not [
        link for link in links if re.search(r"[?&](sort|view|select|peek)=", link)
    ]
    assert "data-list-form" not in page and 'value="all"' not in page
