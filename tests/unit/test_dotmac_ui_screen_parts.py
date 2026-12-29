"""Shared screen parts: entities, relations, previews, navigation, templates.

Entities, relations and previews follow the Sub tests (test_entity_links,
test_record_preview_contract) for the pure parts; navigation is new because the
Sub menu was built from a request and this one from permitted entries.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui.entities import EntityKindSpec, EntityLink, EntityRef, EntityTable
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
from dotmac_ui.navigation import NavEntry, Workspace, build_menu, validate_placement
from dotmac_ui.previews import Fact, PreviewViewer, RecordPreview
from dotmac_ui.relations import Relation
from dotmac_ui.values import StateKind, StateValue, StatusView
from jinja2 import Environment, FileSystemLoader, StrictUndefined

UUID_A = "7d2f4b6e-1c3a-4e5f-8a9b-0c1d2e3f4a5b"
TABLE = EntityTable(
    (
        EntityKindSpec("customer", "/c/{id}", "customer.read", peekable=True),
        EntityKindSpec("ticket", "/t/{id}", "ticket.read"),
    )
)


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


# ------------------------------------------------------------------- values


def test_state_value_keeps_unknown_apart_from_zero() -> None:
    assert StateValue.present(0).is_present
    assert not StateValue.unknown().is_present
    assert StateValue.unknown().placeholder == "Unknown"
    assert StateValue.stale("x", as_of=datetime.now(UTC)).is_stale
    with pytest.raises(ValueError):
        StateValue(StateKind.present)
    with pytest.raises(ValueError):
        StateValue(StateKind.unknown, value=1)
    with pytest.raises(ValueError):
        StateValue.present(1, as_of=datetime(2026, 1, 1))


def test_status_view_refuses_unknown_tone_and_empty_label() -> None:
    assert StatusView("Open", "info").tone == "info"
    with pytest.raises(ValueError):
        StatusView("Open", "purple")
    with pytest.raises(ValueError):
        StatusView(" ", "info")


# ----------------------------------------------------------------- entities


def test_link_needs_permission_and_a_well_formed_id() -> None:
    ref = EntityRef("customer", UUID_A, "Ada")
    link = TABLE.resolve(ref, lambda key: key == "customer.read")
    assert link == EntityLink("Ada", f"/c/{UUID_A}", f"customer:{UUID_A}")
    assert TABLE.resolve(ref, lambda key: False).href is None
    assert (
        TABLE.resolve(EntityRef("customer", "a/../b", "Ada"), lambda k: True).href
        is None
    )
    assert (
        TABLE.resolve(EntityRef("ticket", "TK-0042", "TK-0042"), lambda k: True).peek
        is None
    )


def test_unknown_kind_is_plain_text_and_start_fails_closed() -> None:
    link = TABLE.resolve(EntityRef("invoice", "1", "Inv"), lambda k: True)
    assert (link.href, link.peek) == (None, None)
    with pytest.raises(ValueError):
        TABLE.require({"customer", "invoice"})
    TABLE.require({"customer"})


@pytest.mark.parametrize("kind", ["", "Customer", "a-b", "x" * 33, "a1"])
def test_kind_must_be_lowercase_letters_and_underscore(kind: str) -> None:
    with pytest.raises(ValueError):
        EntityRef(kind, "1", "x")
    with pytest.raises(ValueError):
        EntityKindSpec(kind, "/x/{id}", "p")


@pytest.mark.parametrize(
    "path",
    ["x/{id}", "//evil/{id}", "/x", "/x/{id}/{id}", "/x\\{id}", "/x/{other}{id}"],
)
def test_spec_path_is_local_and_holds_id_once(path: str) -> None:
    with pytest.raises(ValueError):
        EntityKindSpec("thing", path, "p")


def test_duplicate_kind_is_refused() -> None:
    spec = EntityKindSpec("thing", "/t/{id}", "p")
    with pytest.raises(ValueError):
        EntityTable((spec, spec))


def test_entity_link_macro_escapes_and_marks_peek() -> None:
    macro = (
        _env().get_template("dotmac_ui/components/entity_link.html").module.entity_link
    )
    html = str(macro(EntityLink("<b>x</b>", "/c/1", "customer:1")))
    assert "&lt;b&gt;" in html and 'data-peek="customer:1"' in html
    plain = str(macro(EntityLink("Ada", None, None)))
    assert "<a" not in plain and "dmui-entity-link--plain" in plain


# ------------------------------------------------------- relations/previews


def test_relation_rules() -> None:
    link = EntityLink("a", "/a", None)
    Relation("k", "L", StateValue.present(1), "/x", (link,) * 5)
    with pytest.raises(ValueError):
        Relation("k", "L", None, None, (link,) * 6)
    with pytest.raises(ValueError):
        Relation("k", "L", None, "//evil")
    with pytest.raises(ValueError):
        Relation("k", "L", StateValue.present(1), None, no_count_reason="why")


def test_preview_rules() -> None:
    ref = EntityRef("customer", "1", "Ada")
    fact = Fact("Name", StateValue.present("Ada"))
    RecordPreview(ref, None, (fact,) * 8)
    with pytest.raises(ValueError):
        RecordPreview(ref, None, (fact,) * 9)
    with pytest.raises(ValueError):
        Fact("Owner", StateValue.present("not a ref"), "entity")
    with pytest.raises(ValueError):
        Fact("State", StateValue.present("raw"), "status")
    with pytest.raises(ValueError):
        Fact("x", StateValue.present("y"), "other")  # type: ignore[arg-type]
    assert PreviewViewer("u1", lambda key: True).principal_id == "u1"


def test_quick_view_body_renders_every_format() -> None:
    ref = EntityRef("customer", "1", "Ada")
    link = EntityLink("Ada", "/c/1", "customer:1")
    preview = RecordPreview(
        ref,
        StatusView("Active", "positive"),
        (
            Fact("Balance", StateValue.present(("NGN", 1234.5)), "money"),
            Fact("Since", StateValue.present(datetime(2026, 1, 2, tzinfo=UTC)), "date"),
            Fact("Owner", StateValue.present(ref), "entity"),
            Fact("Gone", StateValue.unavailable()),
        ),
    )
    macro = (
        _env()
        .get_template("dotmac_ui/components/quick_view.html")
        .module.quick_view_body
    )
    html = str(macro(preview, "/c/1", {ref: link}))
    assert "NGN 1,234.50" in html and "02 Jan 2026" in html
    assert 'data-qv-href="/c/1"' in html and "Unavailable" in html
    assert 'data-peek="customer:1"' in html


# --------------------------------------------------------------- navigation

WS = (
    Workspace("customers", "Customers", "customers", 2),
    Workspace("overview", "Overview", "overview", 1),
    Workspace("network", "Network", "network", 3),
    Workspace("admin", "Administration", "administration", 4),
)
PLACE = {"home": "overview", "people": "customers", "users": "admin"}


def _menu(entries, path="/", **kw):
    return build_menu(WS, PLACE, entries, path, **kw)


def test_workspaces_are_ordered_and_active_follows_the_longest_prefix() -> None:
    entries = (
        NavEntry("home", "Home", "/admin", 1),
        NavEntry("people", "People", "/admin/people", 1),
        NavEntry("users", "Users", "/admin/users", 1),
    )
    menu = _menu(entries, "/admin/people/42", show_empty=False)
    assert [w.code for w in menu.workspaces] == ["overview", "customers", "admin"]
    active = [w.code for w in menu.workspaces if w.active]
    assert active == ["customers"]
    assert menu.workspaces[1].entries[0].active


def test_installed_but_not_permitted_is_hidden_and_not_installed_is_greyed() -> None:
    menu = _menu((NavEntry("home", "Home", "/admin", 1),), show_empty=True)
    codes = {w.code: w for w in menu.workspaces}
    assert "customers" not in codes  # installed (placement) but nothing permitted
    assert codes["network"].empty and codes["network"].href is None
    hidden = _menu((NavEntry("home", "Home", "/admin", 1),), show_empty=False)
    assert [w.code for w in hidden.workspaces] == ["overview"]


def test_unplaced_entry_stops_the_build() -> None:
    with pytest.raises(ValueError, match="without a workspace"):
        _menu((NavEntry("orphan", "Orphan", "/o", 1),))
    with pytest.raises(ValueError, match="unknown workspaces"):
        validate_placement(WS, {"x": "nowhere"}, ["x"])
    with pytest.raises(ValueError):
        validate_placement(WS + WS[:1], PLACE, [])


def test_entry_href_must_be_local() -> None:
    with pytest.raises(ValueError):
        NavEntry("x", "X", "//evil", 1)


def test_workspace_menu_macro_has_no_script_and_marks_the_current_page() -> None:
    entries = (
        NavEntry("people", "People", "/admin/people", 1),
        NavEntry("users", "Users", "/admin/users", 1),
    )
    menu = build_menu(
        WS,
        {**PLACE, "extra": "customers"},
        (*entries, NavEntry("extra", "Extra", "/admin/extra", 2)),
        "/admin/extra",
        show_empty=True,
    )
    macro = (
        _env()
        .get_template("dotmac_ui/components/workspace_menu.html")
        .module.workspace_menu
    )
    html = str(macro(menu, "/admin/search"))
    assert "<script" not in html and " on" not in re.sub(
        r'"[^"]*"', "", html
    ).lower().replace("data-nav", "")
    assert 'aria-current="page"' in html
    # Workspaces with nothing in them are not drawn at all, not greyed.
    assert "aria-disabled" not in html and "--empty" not in html
    assert html.count("data-nav-entry") >= 3


# ------------------------------------------------------------------ paging


def test_pagination_macro_links_keep_the_query() -> None:
    definition = ListDefinition(
        key="t",
        fields=(
            ListFieldDefinition("name", "Name", searchable=True, sortable=True),
            ListFieldDefinition("status", "Status", filterable=True),
        ),
        default_sort="name",
    )
    query = definition.build_query(
        search="a", filters={"status": "x"}, page=2, per_page=10
    )
    meta = PageMeta.from_query(query, 95)
    macro = (
        _env().get_template("dotmac_ui/components/pagination.html").module.pagination
    )
    html = str(macro(meta, query, "/t"))
    assert "status=x" in html and "page=3" in html and 'aria-current="page"' in html
    assert "11&ndash;20 / 95" in html


def test_data_table_sorts_with_links_and_marks_the_sorted_column() -> None:
    definition = ListDefinition(
        key="t",
        fields=(ListFieldDefinition("name", "Name", sortable=True),),
        default_sort="name",
        default_sort_dir="asc",
    )
    query = definition.build_query(search=None, filters={})
    macro = (
        _env().get_template("dotmac_ui/components/data_table.html").module.data_table
    )
    html = str(
        macro(
            [{"key": "name", "label": "Name", "sortable": True}],
            [1, 2],
            query=query,
            base_url="/t",
            caller=lambda row: f"<td>{row}</td>",
        )
    )
    assert 'aria-sort="ascending"' in html and "dir=desc" in html
    assert html.count("dmui-table__row") == 2


# ---------------------------------------------------------- template rules

_COMMENTS = re.compile(r"\{#.*?#\}|<!--.*?-->", re.S)
_HANDLER = re.compile(r"(?<![\w-])on[a-z]+\s*=\s*[\"']", re.I)
TEMPLATES = sorted(
    (Path(dotmac_ui.template_dir()) / "dotmac_ui" / "components").glob("*.html")
)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_templates_hold_no_inline_script_handler_or_alpine(path: Path) -> None:
    text = _COMMENTS.sub("", path.read_text(encoding="utf-8"))
    assert not re.search(r"<script\b", text)
    assert not _HANDLER.search(text)
    assert not re.search(r"(?<![\w-])(x-[a-z:.-]+|@[a-z.:-]+)\s*=", text)
    assert "/admin" not in text
    assert "tailwind" not in text.lower() and "ops-" not in text and "ws-" not in text
