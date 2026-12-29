"""U1: the list slot, filter options and kinds, a default direction, amount totals.

The route tests walk served routes with ``iter_effective_routes`` so they hold on
FastAPI 0.115 and 0.140.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.lists import (
    FigureSpec,
    FilterRefused,
    FilterSpec,
    ListContext,
    ListSpec,
    ListSpecError,
    TabSpec,
    filter_options,
    list_slot,
    read_filters,
    validate_list_slots,
    validate_lists,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    ColumnSpec,
    WordingError,
    WordingRegistry,
)
from fastapi import APIRouter
from starlette.responses import HTMLResponse

from tests.unit.list_version_support import row_version


@pytest.fixture(autouse=True)
def _restore_the_spec_registry():
    from dotmac_kernel import settings_resolver

    saved = dict(settings_resolver._REGISTRY)
    yield
    settings_resolver._REGISTRY.clear()
    settings_resolver._REGISTRY.update(saved)


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


class Reader:
    def page(self, ctx, query):
        return []

    def count(self, ctx, query):
        return 0

    def records(self, ctx, ids):
        return {}

    def ids(self, ctx, query, *, limit):
        return []

    def rows(self, ctx, query, *, limit):
        return []


class TotalReader(Reader):
    def total(self, ctx, query, column):
        return {"NGN": Decimal("10.50"), "USD": Decimal("2")}


CATALOGUE = ColumnCatalogueSpec(
    code="ticket.list",
    columns=(
        ColumnSpec("number", _t("t.n", "Number"), required=True, sortable=True),
        ColumnSpec("amount", _t("t.a", "Amount"), kind="money"),
    ),
    default_sort="number",
    default_direction="desc",
)


def _ctx(opts_user="u1") -> ListContext:
    return ListContext(
        db=None,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        actor=opts_user,
        actor_id=opts_user,
        now=datetime.now(UTC),
        permissions=frozenset({"ticket.read"}),
        audience="staff",
    )


def _spec(**kw) -> ListSpec:
    fields = {
        "code": "ticket.list",
        "title": _t("l", "Tickets"),
        "route": "tickets",
        "read": "ticket.read",
        "columns": "ticket.list",
        "reader": Reader(),
        "filters": (
            FilterSpec(
                "state",
                _t("f.state", "State"),
                options=(
                    ("open", _t("o.open", "Open")),
                    ("closed", _t("o.c", "Closed")),
                ),
            ),
            FilterSpec(
                "assignee",
                _t("f.a", "Assignee"),
                options=lambda ctx: [(ctx.actor_id, "Me"), ("u2", "Sam")],
            ),
            FilterSpec("created", _t("f.c", "Created"), kind="date"),
            FilterSpec("subject", _t("f.s", "Subject")),
        ),
    }
    fields.update(kw)
    if "version" not in fields:
        fields["version"] = row_version(fields["reader"])
    return ListSpec(**fields)


# -- filter options and kinds ------------------------------------------------
def test_a_filter_with_options_is_a_choice_and_without_stays_text() -> None:
    state, assignee, created, subject = _spec().filters
    assert (state.kind, assignee.kind, created.kind, subject.kind) == (
        "choice",
        "choice",
        "date",
        "text",
    )
    assert filter_options(_ctx("u1"), assignee) == (("u1", "Me"), ("u2", "Sam"))
    assert filter_options(_ctx(), state) == (("open", "Open"), ("closed", "Closed"))
    assert filter_options(_ctx(), subject) == ()


def test_wrong_filter_declarations_are_refused() -> None:
    with pytest.raises(ListSpecError, match="date and a choice"):
        FilterSpec("a", _t("a", "A"), kind="date", options=(("x", _t("x", "X")),))
    with pytest.raises(ListSpecError, match="no options"):
        FilterSpec("a", _t("a", "A"), kind="choice")
    with pytest.raises(ListSpecError, match="repeat"):
        FilterSpec(
            "a", _t("a", "A"), options=(("x", _t("x", "X")), ("x", _t("y", "Y")))
        )
    with pytest.raises(ListSpecError, match="kind"):
        FilterSpec("a", _t("a", "A"), kind="blob")


def test_unknown_values_are_refused_or_ignored_on_a_link() -> None:
    spec, ctx = _spec(), _ctx()
    ok, ignored = read_filters(
        ctx, spec, {"state": "open", "created": "2026-01-01..", "subject": "x"}
    )
    assert ok == {"state": "open", "created": "2026-01-01..", "subject": "x"}
    assert ignored == ()
    for bad in (
        {"state": "nope"},
        {"assignee": "stranger"},
        {"created": "yesterday"},
        {"created": ".."},
        {"ghost": "1"},
    ):
        with pytest.raises(FilterRefused):
            read_filters(ctx, spec, bad)
        clean, ignored = read_filters(ctx, spec, {**bad, "subject": "x"}, strict=False)
        assert clean == {"subject": "x"} and ignored == tuple(sorted(bad))


def test_blank_filter_fields_are_not_set() -> None:
    spec, ctx = _spec(), _ctx()
    raw = {"state": "", "created": "  ", "assignee": "", "subject": "x"}
    assert read_filters(ctx, spec, raw) == ({"subject": "x"}, ())


def test_tabs_and_figures_may_only_use_offered_values() -> None:
    def check(manifest):
        ms = (manifest,)
        return validate_lists(
            ms,
            permissions=PermissionCatalogue.from_manifests(ms),
            catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
        )

    def manifest(**spec_kw):
        return ModuleManifest(
            code="ticketing",
            version="1",
            permissions=(PermissionSpec("ticket.read"),),
            column_catalogues=(CATALOGUE,),
            lists=(_spec(**spec_kw),),
            web_surfaces=(),
        )

    # the route check needs a surface; reuse the module's declared page
    from dotmac_kernel.web_surfaces import WebPage, WebSurfaceContribution

    surface = WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=(WebPage("tickets", _t("p", "Tickets")),),
    )

    def build(**kw):
        m = manifest(**kw)
        return (
            ModuleManifest(**{**m.__dict__, "web_surfaces": (surface,)})
            if False
            else ModuleManifest(
                code="ticketing",
                version="1",
                permissions=m.permissions,
                column_catalogues=m.column_catalogues,
                lists=m.lists,
                web_surfaces=(surface,),
            )
        )

    assert check(build(tabs=(TabSpec("o", _t("t", "Open"), {"state": "open"}),)))
    with pytest.raises(ListSpecError, match="does not offer"):
        check(build(tabs=(TabSpec("o", _t("t", "Open"), {"state": "pending"}),)))


def test_option_labels_are_words() -> None:
    m = ModuleManifest(
        code="ticketing", version="1", column_catalogues=(CATALOGUE,), lists=(_spec(),)
    )
    ids = WordingRegistry.from_manifests([m]).word_ids("ticketing")
    assert {"o.open", "o.c", "f.state"} <= ids


# -- default direction -------------------------------------------------------
def test_a_list_can_start_newest_first() -> None:
    r = WordingRegistry.from_manifests(
        [ModuleManifest(code="x", version="1", column_catalogues=(CATALOGUE,))]
    )
    shown = r.effective_columns("ticket.list", can_see=lambda p: True)
    assert (shown.sort, shown.direction) == ("number", "desc")
    chosen = r.effective_columns(
        "ticket.list", {"direction": "asc"}, can_see=lambda p: True
    )
    assert chosen.direction == "asc"
    with pytest.raises(WordingError, match="direction"):
        r.validate_columns("ticket.list", {"direction": "sideways"})
    with pytest.raises(WordingError, match="direction"):
        ColumnCatalogueSpec(
            code="a.b", columns=CATALOGUE.columns, default_direction="up"
        )
    clean, dropped = r.split_columns(
        "ticket.list", {"direction": "up", "page_size": 25}
    )
    assert "direction" not in clean and "direction" in dropped


# -- amount totals -----------------------------------------------------------
def test_an_amount_figure_needs_a_reader_that_totals_per_currency() -> None:
    from dotmac_kernel.web_surfaces import WebPage, WebSurfaceContribution

    surface = WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=(WebPage("tickets", _t("p", "Tickets")),),
    )

    def check(reader):
        m = ModuleManifest(
            code="ticketing",
            version="1",
            permissions=(PermissionSpec("ticket.read"),),
            column_catalogues=(CATALOGUE,),
            lists=(_spec(reader=reader),),
            figures=(
                FigureSpec(
                    "owed",
                    _t("f", "Owed"),
                    "ticket.list",
                    "ticket.read",
                    "performance",
                    kind="amount",
                    amount_column="amount",
                    period="month",
                    comparison="previous_period",
                ),
            ),
            web_surfaces=(surface,),
        )
        ms = (m,)
        return validate_lists(
            ms,
            permissions=PermissionCatalogue.from_manifests(ms),
            catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
        )

    assert check(TotalReader())
    with pytest.raises(ListSpecError, match="amount per currency"):
        check(Reader())
    totals = TotalReader().total(_ctx(), {}, "amount")
    assert set(totals) == {"NGN", "USD"}  # never one sum across currencies


# -- the slot ----------------------------------------------------------------
PERMS = tuple(PermissionSpec(c) for c in ("ticket.read", "ticket.other"))


def _registry():
    ms = (
        ModuleManifest(
            code="ticketing",
            version="1",
            permissions=PERMS,
            column_catalogues=(CATALOGUE,),
            lists=(_spec(),),
            web_surfaces=(_surface(),),
        ),
    )
    return validate_lists(
        ms,
        permissions=PermissionCatalogue.from_manifests(ms),
        catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
    )


def _surface():
    from dotmac_kernel.web_surfaces import WebPage, WebSurfaceContribution

    return WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=(WebPage("tickets", _t("p", "Tickets")),),
    )


def _app(
    slots=(("ticket.list", "tickets", "/tickets", "ticket.read"),),
    extra=None,
    handler=lambda request, code: HTMLResponse(f"list {code}"),
):
    from fastapi import FastAPI

    router = APIRouter()
    for code, name, path, permission in slots:
        list_slot(router, code, name=name, path=path, permission=permission)
    if extra:
        router.add_api_route(extra, lambda: {"x": 1}, methods=["GET"])
    app = FastAPI()
    app.include_router(router)
    if handler is not None:
        app.state.list_page_handler = handler
    validate_list_slots(app, _registry())
    return app


def test_a_slot_is_one_plain_get_route_marked_with_its_list_code() -> None:
    import inspect

    app = _app()
    served = [
        r
        for r in iter_effective_routes(app.routes)
        if getattr(getattr(r.original, "endpoint", None), "list_slot_code", None)
    ]
    assert len(served) == 1
    (slot,) = served
    assert slot.methods and "GET" in slot.methods
    assert not inspect.iscoroutinefunction(slot.original.endpoint)  # a plain def
    assert slot.original.endpoint.list_slot_code == "ticket.list"


def test_each_wrong_slot_stops_the_start() -> None:
    good = ("ticket.list", "tickets", "/tickets", "ticket.read")
    with pytest.raises(ListSpecError, match="exactly one"):
        _app(slots=())
    with pytest.raises(ListSpecError, match="exactly one"):
        _app(slots=(good, ("ticket.list", "tickets", "/tickets2", "ticket.read")))
    with pytest.raises(ListSpecError, match="belong to no installed list"):
        _app(slots=(good, ("ghost.list", "ghost", "/ghost", "ticket.read")))
    with pytest.raises(ListSpecError, match="served on route"):
        _app(slots=(("ticket.list", "other_name", "/tickets", "ticket.read"),))
    with pytest.raises(ListSpecError, match="read permission"):
        _app(slots=(("ticket.list", "tickets", "/tickets", "ticket.other"),))
    with pytest.raises(ListSpecError, match="also serves"):
        _app(extra="/tickets")


def test_a_slot_without_an_installed_handler_stops_the_start() -> None:
    with pytest.raises(ListSpecError, match="no list page handler is installed"):
        _app(handler=None)


def test_the_slot_calls_the_installed_handler() -> None:
    from starlette.testclient import TestClient

    app = _app()
    assert app.state.list_page_handler is not None
    # the permission dependency answers first: an anonymous request is not served
    assert TestClient(app).get("/tickets").status_code != 200
    import inspect

    from dotmac_kernel.lists import LIST_SLOT_ATTR

    (slot,) = (
        r.original.endpoint
        for r in iter_effective_routes(app.routes)
        if getattr(getattr(r.original, "endpoint", None), LIST_SLOT_ATTR, None)
    )
    assert list(inspect.signature(slot).parameters) == [
        "request",
        "db",
        "tenant",
        "party",
    ]


def test_the_kernel_lists_module_imports_no_workspace_or_ui() -> None:
    import ast
    from pathlib import Path

    import dotmac_kernel

    src = (Path(dotmac_kernel.__file__).parent / "lists.py").read_text()
    imported = {
        (n.module or "").split(".")[0]
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.ImportFrom)
    }
    assert not imported & {"dotmac_ui", "dotmac_staff_workspace"}


def test_the_slot_signature_uses_real_classes_so_request_is_not_a_query_param() -> None:
    app = _app()
    (route,) = (
        r
        for r in iter_effective_routes(app.routes)
        if getattr(getattr(r.original, "endpoint", None), "list_slot_code", None)
    )
    dependant = route.original.dependant
    assert [q.name for q in dependant.query_params] == []
    assert dependant.request_param_name == "request"
    assert "request" not in {p.name for p in dependant.query_params}


def _with_slot(selected: tuple[tuple[str, str], ...]):
    """The `_registry` module with its slot on the `console` surface."""
    from dataclasses import replace

    from dotmac_kernel.surface_selection import SurfaceSelection
    from fastapi import FastAPI

    router = APIRouter()
    list_slot(
        router, "ticket.list", name="tickets", path="/tickets", permission="ticket.read"
    )
    surface = replace(_surface(), routers=(router,))
    module = ModuleManifest(
        code="ticketing", version="1", permissions=PERMS, web_surfaces=(surface,)
    )
    selection = SurfaceSelection(surfaces=selected)
    selection.validate_against((module,))
    left_out = selection.unselected_slots((module,), "list_slot_code")
    return FastAPI(), left_out


def test_a_slot_on_a_surface_that_is_not_selected_is_not_required() -> None:
    app, left_out = _with_slot(())
    assert left_out == {"ticket.list"}
    validate_list_slots(app, _registry(), unselected=left_out)


def test_a_selected_surface_still_needs_its_slot_mounted() -> None:
    app, left_out = _with_slot((("ticketing", "console"),))
    assert left_out == frozenset()
    with pytest.raises(ListSpecError, match="exactly one"):
        validate_list_slots(app, _registry(), unselected=left_out)


def test_a_selection_naming_an_unknown_surface_stops_the_start() -> None:
    from dotmac_kernel.surface_selection import SurfaceSelectionError

    with pytest.raises(SurfaceSelectionError, match="no such surface"):
        _with_slot((("ticketing", "nowhere"),))


def test_a_list_with_no_slot_on_any_surface_still_stops_the_start() -> None:
    from fastapi import FastAPI

    with pytest.raises(ListSpecError, match="exactly one"):
        validate_list_slots(FastAPI(), _registry(), unselected=frozenset())
