"""Step 1 of declared records: the command context, record references, the record
filter, form fields, relations, records and their start-up checks.

Every start-up check has a planted bad example it must catch. Route walks use
``iter_effective_routes`` so they hold on FastAPI 0.115 and 0.140.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    run_action,
)
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    ActionField,
    ActionRefused,
    ActionSpec,
    FieldErrors,
    FilterRefused,
    FilterSpec,
    ListContext,
    ListRegistry,
    ListSpec,
    ListSpecError,
    action_initial,
    clean_action_values,
    read_filters,
    validate_lists,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.records import (
    EntriesSection,
    Entry,
    FactsSection,
    RecordRef,
    RecordRegistry,
    RecordSpec,
    RecordSpecError,
    RelationSpec,
    record_slot,
    relation_filters,
    validate_record_slots,
    validate_records,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebPage, WebSurfaceContribution
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec, WordingRegistry
from fastapi import APIRouter, FastAPI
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


# -- two small modules: customers (a record) and tickets (a list that links) ---
class Reader:
    def __init__(self, rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self.data = {str(r["id"]): dict(r) for r in rows}

    def page(self, ctx, query):
        return list(self.data.values())

    def count(self, ctx, query):
        return len(self.data)

    def records(self, ctx, ids):
        return {i: self.data[i] for i in ids if i in self.data}

    def ids(self, ctx, query, *, limit):
        return list(self.data)[:limit]

    def rows(self, ctx, query, *, limit):
        return list(self.data.values())[:limit]


CUSTOMER_FACTS = ColumnCatalogueSpec(
    code="customers.record",
    columns=(
        ColumnSpec("name", _t("c.name", "Name"), required=True),
        ColumnSpec("account", _t("c.account", "Account")),
        ColumnSpec("status", _t("c.status", "Status"), kind="status"),
        ColumnSpec("notes", _t("c.notes", "Notes"), kind="note"),
    ),
)
CUSTOMER_LIST_COLUMNS = ColumnCatalogueSpec(
    code="customers.list",
    columns=(ColumnSpec("name", _t("cl.name", "Name"), required=True, sortable=True),),
    default_sort="name",
)
TICKET_COLUMNS = ColumnCatalogueSpec(
    code="tickets.list",
    columns=(ColumnSpec("number", _t("t.n", "Number"), required=True, sortable=True),),
    default_sort="number",
)

LOG: list[tuple[str, str, dict, Any, frozenset[str], str]] = []


def _command(ctx, record_id, values, expected_version):
    LOG.append(
        (
            ctx.actor_id,
            record_id,
            dict(values),
            expected_version,
            ctx.permissions,
            ctx.key,
        )
    )
    return "new-1" if record_id == "" else None


def _customer_list(**kw) -> ListSpec:
    fields: dict[str, Any] = {
        "code": "customers.list",
        "title": _t("cl.title", "Customers"),
        "route": "customers",
        "read": "customers.read",
        "columns": "customers.list",
        "reader": Reader([{"id": "c1", "name": "Ada", "version": "v1"}]),
        "actions": (
            ActionSpec(
                "edit",
                _t("cl.edit", "Edit"),
                "customers.write",
                _command,
                fields=(
                    ActionField(
                        "name", _t("cl.f.name", "Name"), required=True, max_length=10
                    ),
                ),
                initial=lambda ctx, rec: {"name": rec["name"], "other": "x"},
            ),
            ActionSpec(
                "new",
                _t("cl.new", "New customer"),
                "customers.write",
                _command,
                on="list",
                fields=(ActionField("name", _t("cl.f.name", "Name"), required=True),),
            ),
        ),
    }
    fields.update(kw)
    if "version" not in fields:
        fields["version"] = row_version(fields["reader"])
    return ListSpec(**fields)


def _ticket_list(**kw) -> ListSpec:
    fields: dict[str, Any] = {
        "code": "tickets.list",
        "title": _t("tl.title", "Tickets"),
        "route": "tickets",
        "read": "tickets.read",
        "columns": "tickets.list",
        "reader": Reader([{"id": "t1", "number": "T-1", "version": 1}]),
        "filters": (
            FilterSpec("customer", _t("tl.f.customer", "Customer"), record="customer"),
            FilterSpec(
                "status",
                _t("tl.f.status", "Status"),
                options=(("open", _t("tl.o", "Open")),),
            ),
        ),
        "actions": (
            ActionSpec(
                "new",
                _t("tl.new", "New ticket"),
                "tickets.write",
                _command,
                on="list",
                fields=(
                    ActionField(
                        "customer",
                        _t("tl.f.c", "Customer"),
                        "record",
                        record="customer",
                    ),
                ),
            ),
        ),
    }
    fields.update(kw)
    if "version" not in fields:
        fields["version"] = row_version(fields["reader"])
    return ListSpec(**fields)


def _surface(*pages: str) -> WebSurfaceContribution:
    return WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=tuple(WebPage(p, _t(f"p.{p}", p)) for p in pages),
    )


def _record(**kw) -> RecordSpec:
    fields: dict[str, Any] = {
        "kind": "customer",
        "name": _t("rec.customer", "Customer"),
        "list_code": "customers.list",
        "route": "detail",
        "title": "name",
        "subtitle": "account",
        "badges": ("status",),
        "facts": "customers.record",
        "sections": (
            EntriesSection(
                "history",
                _t("rec.history", "History"),
                lambda ctx, rid, *, limit, offset: [
                    Entry("e1", datetime.now(UTC), "Sam", "Renamed")
                ],
                read="customers.read",
                add="edit",
            ),
        ),
    }
    fields.update(kw)
    return RecordSpec(**fields)


def _relation(**kw) -> RelationSpec:
    fields: dict[str, Any] = {
        "key": "tickets",
        "label": _t("rel.tickets", "Tickets"),
        "of": "customer",
        "list_code": "tickets.list",
        "filter": "customer",
        "filters": {"status": "open"},
        "create": "new",
        "position": 10,
    }
    fields.update(kw)
    return RelationSpec(**fields)


def _customers(
    *,
    record=None,
    lists=None,
    relations=(),
    catalogues=None,
    pages=("customers", "detail"),
):
    return ModuleManifest(
        code="customers",
        version="1",
        permissions=tuple(
            PermissionSpec(c) for c in ("customers.read", "customers.write")
        ),
        column_catalogues=tuple(catalogues or (CUSTOMER_FACTS, CUSTOMER_LIST_COLUMNS)),
        lists=tuple(lists if lists is not None else (_customer_list(),)),
        records=(record or _record(),),
        relations=tuple(relations),
        web_surfaces=(_surface(*pages),),
    )


def _tickets(*, lists=None, relations=()):
    return ModuleManifest(
        code="ticketing",
        version="1",
        permissions=tuple(PermissionSpec(c) for c in ("tickets.read", "tickets.write")),
        column_catalogues=(TICKET_COLUMNS,),
        lists=tuple(lists if lists is not None else (_ticket_list(),)),
        relations=tuple(relations),
        web_surfaces=(_surface("tickets"),),
    )


def _check(*manifests, app_relations=(), expect_lists=True):
    permissions = PermissionCatalogue.from_manifests(manifests)
    catalogues = WordingRegistry.from_manifests(manifests).catalogue_map()
    lists = validate_lists(manifests, permissions=permissions, catalogues=catalogues)
    return validate_records(
        manifests,
        lists=lists,
        permissions=permissions,
        catalogues=catalogues,
        app_relations=app_relations,
    )


def _ctx(
    db=None,
    perms=("customers.read", "customers.write", "tickets.read", "tickets.write"),
    actor="alice",
):
    return ListContext(
        db=db,
        tenant_id=uuid4(),
        actor=actor,
        actor_id=actor,
        now=datetime.now(UTC),
        permissions=frozenset(perms),
        audience="staff",
    )


# -- RecordRef ------------------------------------------------------------------
def test_a_record_reference_is_a_kind_an_id_and_a_name() -> None:
    ref = RecordRef("customer", 7, "Ada")
    assert (ref.kind, ref.id, ref.label) == ("customer", "7", "Ada")
    for bad in (
        ("Customer", "1", "x"),
        ("customer", "", "x"),
        ("customer", "9" * 65, "x"),
    ):
        with pytest.raises(RecordSpecError):
            RecordRef(*bad)


# -- action fields ----------------------------------------------------------------
def test_wrong_field_declarations_are_refused() -> None:
    with pytest.raises(ListSpecError, match="kind must be one of"):
        ActionField("x", _t("x", "X"), "color")
    with pytest.raises(ListSpecError, match="max_length"):
        ActionField("x", _t("x", "X"), "date", max_length=3)
    with pytest.raises(ListSpecError, match="min_value and max_value"):
        ActionField("x", _t("x", "X"), "text", min_value=1)
    with pytest.raises(ListSpecError, match="min_value exceeds"):
        ActionField("x", _t("x", "X"), "number", min_value=5, max_value=1)
    with pytest.raises(ListSpecError, match="names its kind"):
        ActionField("x", _t("x", "X"), "record")
    with pytest.raises(ListSpecError, match="names its kind"):
        ActionField("x", _t("x", "X"), "text", record="customer")
    with pytest.raises(ListSpecError, match="only a select"):
        ActionField("x", _t("x", "X"), "text", options=(("a", _t("a", "A")),))
    with pytest.raises(ListSpecError, match="only a select"):
        ActionField("x", _t("x", "X"), "select")
    assert ActionField("x", _t("x", "X"), "select", options=lambda ctx: [("a", "A")])


def test_each_kind_is_checked_and_every_error_keeps_what_was_typed() -> None:
    class Looks:
        def exists(self, ctx, kind, rid):
            return (kind, rid) == ("customer", "c1")

    def action(**kw):
        return ActionSpec(
            "go",
            _t("go", "Go"),
            "p",
            _command,
            fields=(
                ActionField("name", _t("f1", "Name"), required=True, max_length=5),
                ActionField("n", _t("f2", "N"), "number", min_value=1, max_value=10),
                ActionField("d", _t("f3", "D"), "date"),
                ActionField("e", _t("f4", "E"), "email"),
                ActionField(
                    "s", _t("f5", "S"), "select", options=lambda ctx: [("a", "A")]
                ),
                ActionField("ok", _t("f6", "Ok"), "checkbox"),
                ActionField("c", _t("f7", "C"), "record", record="customer"),
            ),
        )

    ctx = _ctx()
    good = {
        "name": " Ada ",
        "n": "3.5",
        "d": "2026-12-19",
        "e": "a@b.co",
        "s": "a",
        "ok": "on",
        "c": "c1",
    }
    assert clean_action_values(ctx, action(), good, records=Looks()) == {
        "name": "Ada",
        "n": "3.5",
        "d": "2026-12-19",
        "e": "a@b.co",
        "s": "a",
        "ok": "1",
        "c": "c1",
    }
    # blank optional fields are left out; an unticked box is "0"
    assert clean_action_values(ctx, action(), {"name": "x"}, records=Looks()) == {
        "name": "x",
        "ok": "0",
    }
    bad = {
        "name": "toolong!",
        "n": "11",
        "d": "19/12",
        "e": "nope",
        "s": "z",
        "c": "c9",
    }
    with pytest.raises(FieldErrors) as caught:
        clean_action_values(ctx, action(), bad, records=Looks())
    err = caught.value
    assert set(err.errors) == {"name", "n", "d", "e", "s", "c"}
    assert err.errors["name"].word is FIELD_ERROR_WORDS["too_long"]
    assert err.errors["name"].params == {"limit": "5"}
    assert err.errors["n"].word is FIELD_ERROR_WORDS["too_large"]
    assert (
        err.values["name"] == "toolong!" and err.values["d"] == "19/12"
    )  # typed values kept
    with pytest.raises(FieldErrors) as missing:
        clean_action_values(ctx, action(), {}, records=Looks())
    assert missing.value.errors["name"].word is FIELD_ERROR_WORDS["required"]
    assert Decimal("3.5")  # numbers are exact text, never float


def test_an_undeclared_field_and_a_record_field_without_a_lookup_are_refused() -> None:
    act = _customer_list().action("edit")
    with pytest.raises(ActionRefused, match="undeclared_field"):
        clean_action_values(_ctx(), act, {"name": "A", "csrf_token": "x"})
    rec = _ticket_list().action("new")
    with pytest.raises(FieldErrors) as e:
        clean_action_values(_ctx(), rec, {"customer": "c1"})  # no lookup: closed
    assert e.value.errors["customer"].word is FIELD_ERROR_WORDS["not_found"]


def test_initial_values_are_only_the_declared_fields() -> None:
    ctx = _ctx()
    edit = _customer_list().action("edit")
    assert action_initial(ctx, edit, {"name": "Ada"}) == {"name": "Ada"}


# -- action specs and their start-up checks ------------------------------------------
def test_a_list_action_has_no_record_and_a_red_or_bulk_action_must_confirm() -> None:
    with pytest.raises(ListSpecError, match="on the list"):
        ActionSpec(
            "a", _t("a", "A"), "p", _command, on="list", bulk=True, confirm=_t("c", "C")
        )
    with pytest.raises(ListSpecError, match="on the list"):
        ActionSpec(
            "a", _t("a", "A"), "p", _command, on="list", applies_to=lambda r: True
        )
    with pytest.raises(ListSpecError, match="on must be one of"):
        ActionSpec("a", _t("a", "A"), "p", _command, on="page")
    assert ActionSpec("a", _t("a", "A"), "p", _command, on="list").row is False
    red = ActionSpec(
        "del", _t("d", "Delete"), "customers.write", _command, tone="negative"
    )
    with pytest.raises(ListSpecError, match="red"):
        _check(
            _customers(
                lists=(_customer_list(actions=(red,)),), record=_record(sections=())
            ),
            _tickets(),
            app_relations=(_relation(),),
        )
    confirmed = ActionSpec(
        "del",
        _t("d", "Delete"),
        "customers.write",
        _command,
        tone="negative",
        confirm=_t("dc", "Deletes it"),
    )
    _check(
        _customers(
            lists=(_customer_list(actions=(confirmed,)),), record=_record(sections=())
        ),
        _tickets(),
        app_relations=(_relation(),),
    )


def test_a_note_column_is_for_facts_and_a_list_refuses_it() -> None:
    noted = ColumnCatalogueSpec(
        code="customers.list",
        columns=(
            ColumnSpec("name", _t("cl.name", "Name"), required=True, sortable=True),
            ColumnSpec("memo", _t("cl.memo", "Memo"), kind="note"),
        ),
        default_sort="name",
    )
    with pytest.raises(ListSpecError, match="'note'"):
        _check(_customers(catalogues=(CUSTOMER_FACTS, noted)), _tickets())
    _check(
        _customers(), _tickets(), app_relations=(_relation(),)
    )  # as facts it is fine


# -- the record filter ---------------------------------------------------------------
def test_a_record_filter_is_declared_by_kind_and_refused_to_who_may_not_read_it() -> (
    None
):
    flt = FilterSpec("customer", _t("f", "Customer"), record="customer")
    assert flt.kind == "record"
    with pytest.raises(ListSpecError, match="record filter"):
        FilterSpec("c", _t("f", "C"), record="customer", options=(("a", _t("a", "A")),))
    with pytest.raises(ListSpecError, match="naming no kind"):
        FilterSpec("c", _t("f", "C"), kind="record")
    spec = _ticket_list()
    reads = {"customer": "customers.read"}
    can = _ctx()
    assert read_filters(can, spec, {"customer": "c1"}, record_reads=reads)[0] == {
        "customer": "c1"
    }
    cannot = _ctx(perms=("tickets.read",))
    with pytest.raises(FilterRefused) as hidden:
        read_filters(cannot, spec, {"customer": "c1"}, record_reads=reads)
    with pytest.raises(FilterRefused) as undeclared:
        read_filters(cannot, spec, {"ghost": "c1"}, record_reads=reads)
    # to a person who may not read customers it is worded as an unknown filter
    assert str(hidden.value).replace("'customer'", "X") == str(
        undeclared.value
    ).replace("'ghost'", "X").replace(
        "is not a filter of this list", "is not a filter of this list"
    )
    # a link someone followed: ignored and reported, never applied
    assert read_filters(
        cannot, spec, {"customer": "c1"}, strict=False, record_reads=reads
    ) == (
        {},
        ("customer",),
    )
    # closed without the map, and for a padded or oversized id
    with pytest.raises(FilterRefused):
        read_filters(can, spec, {"customer": "c1"})
    with pytest.raises(FilterRefused, match="record id"):
        read_filters(can, spec, {"customer": "9" * 65}, record_reads=reads)


# -- records, relations and the start-up checks ----------------------------------------
def test_a_coherent_pair_of_modules_passes_and_relations_are_ordered() -> None:
    reg = _check(
        _customers(),
        _tickets(
            relations=(_relation(key="b", position=2), _relation(key="a", position=2))
        ),
    )
    assert reg.kinds() == ("customer",)
    assert reg.read_permissions() == {"customer": "customers.read"}
    assert reg.left_out == ()
    ctx = _ctx()
    assert [r.key for r in reg.visible_relations(ctx, "customer")] == ["a", "b"]
    assert relation_filters(_relation(), "c1") == {"status": "open", "customer": "c1"}


def test_each_wrong_record_declaration_stops_the_start() -> None:
    cases: list[tuple[Any, str]] = [
        (_customers(record=_record(list_code="ghost.list")), "unknown list"),
        (_customers(record=_record(list_code="tickets.list")), "does not declare"),
        (_customers(pages=("customers",)), "route"),
        (_customers(record=_record(facts="nothing")), "facts catalogue"),
        (_customers(record=_record(title="ghost")), "title"),
        (_customers(record=_record(subtitle="ghost")), "subtitle"),
        (_customers(record=_record(badges=("ghost",))), "badge"),
        (
            _customers(
                record=_record(
                    sections=(
                        EntriesSection(
                            "h", _t("h", "H"), lambda *a, **k: [], read="ghost.read"
                        ),
                    )
                )
            ),
            "undeclared permission",
        ),
        (
            _customers(
                record=_record(
                    sections=(
                        EntriesSection(
                            "h", _t("h", "H"), lambda *a, **k: [], add="ghost"
                        ),
                    )
                )
            ),
            "record action",
        ),
        (
            # a list action cannot be drawn under a record's history
            _customers(
                record=_record(
                    sections=(
                        EntriesSection(
                            "h", _t("h", "H"), lambda *a, **k: [], add="new"
                        ),
                    )
                )
            ),
            "record action",
        ),
        (
            _customers(
                record=_record(
                    sections=(
                        FactsSection("f", _t("f", "F"), "nothing", lambda ctx, rid: {}),
                    )
                )
            ),
            "catalogue",
        ),
    ]
    for manifest, match in cases:
        with pytest.raises(RecordSpecError, match=match):
            _check(manifest, _tickets())
    with pytest.raises(RecordSpecError, match="repeats a section"):
        _record(
            sections=(
                EntriesSection("h", _t("h", "H"), lambda *a, **k: []),
                EntriesSection("h", _t("h2", "H2"), lambda *a, **k: []),
            )
        )
    with pytest.raises(RecordSpecError, match="declared by both"):
        RecordRegistry([("a", _record()), ("b", _record())])


def test_each_wrong_relation_stops_the_start_and_a_missing_side_is_recorded() -> None:
    rel = _relation
    with pytest.raises(RecordSpecError, match="declared by both"):
        _check(_customers(), _tickets(relations=(rel(),)), app_relations=(rel(),))
    with pytest.raises(RecordSpecError, match="no record filter"):
        _check(_customers(), _tickets(relations=(rel(filter="status", filters={}),)))
    with pytest.raises(RecordSpecError, match="unknown filter"):
        _check(_customers(), _tickets(relations=(rel(filters={"ghost": "1"}),)))
    with pytest.raises(RecordSpecError, match="unknown action"):
        _check(_customers(), _tickets(relations=(rel(create="ghost"),)))
    on_record = ActionSpec("touch", _t("tl.touch", "Touch"), "tickets.write", _command)
    with_touch = _ticket_list(actions=(*_ticket_list().actions, on_record))
    with pytest.raises(RecordSpecError, match="not a list action"):
        _check(
            _customers(),
            _tickets(lists=(with_touch,), relations=(rel(create="touch"),)),
        )
    with pytest.raises(RecordSpecError, match="fixes the filter"):
        rel(filters={"customer": "x"})
    # the record filter of an installed kind needs a relation to reach it
    with pytest.raises(RecordSpecError, match="no relation reaches"):
        _check(_customers(), _tickets())
    # misspelt `of` / `list_code`: not an error, never silent
    reg = _check(
        _customers(),
        _tickets(
            relations=(
                rel(),
                rel(key="x", of="custmer"),
                rel(key="y", list_code="tickets.lst"),
            )
        ),
    )
    assert reg.left_out_tokens() == {"relation:custmer.x", "relation:customer.y"}
    # tickets without customers: the relation and the filter and the field are left out
    only_tickets = _check(_tickets(relations=(rel(),)))
    assert only_tickets.left_out_tokens() == {
        "relation:customer.tickets",
        "filter:tickets.list.customer",
        "field:tickets.list.new.customer",
    }
    assert only_tickets.visible_relations(_ctx(), "customer") == ()


def test_the_app_may_own_a_link_and_declare_the_relation() -> None:
    reg = _check(_customers(), _tickets(), app_relations=(_relation(),))
    assert reg.relation_owner("customer", "tickets") == "app"


# -- what a viewer may see -------
def test_a_relation_is_absent_without_the_target_lists_read_permission() -> None:
    reg = _check(_customers(), _tickets(), app_relations=(_relation(),))
    assert [r.key for r in reg.visible_relations(_ctx(), "customer")] == ["tickets"]
    no_tickets = _ctx(perms=("customers.read",))
    assert reg.visible_relations(no_tickets, "customer") == ()  # no count, no hint
    no_customers = _ctx(perms=("tickets.read",))
    assert reg.visible_relations(no_customers, "customer") == ()


def test_a_reference_is_left_out_whole_for_a_viewer_who_may_not_read_its_kind() -> None:
    reg = _check(_customers(), _tickets(), app_relations=(_relation(),))
    ref = RecordRef("customer", "c1", "Ada")
    assert reg.visible_ref(_ctx(), ref) == ref
    assert reg.visible_ref(_ctx(perms=("tickets.read",)), ref) is None
    assert reg.visible_ref(_ctx(), RecordRef("ghost", "1", "x")) is None
    assert reg.visible_ref(_ctx(), None) is None


def test_a_record_answers_missing_foreign_forbidden_and_malformed_alike() -> None:
    def loader(ctx, rid):
        if rid == "boom":
            raise ValueError("not an id")
        return {"name": {"label": "Ada"}} if rid == "c1" else None

    reg = _check(
        _customers(record=_record(loader=loader)),
        _tickets(),
        app_relations=(_relation(),),
    )
    ctx = _ctx()
    assert reg.load(ctx, "customer", "c1") == {"name": {"label": "Ada"}}
    assert reg.ref(ctx, "customer", "c1") == RecordRef("customer", "c1", "Ada")
    for rid in ("c9", "boom", "", " c1", "9" * 65):
        assert reg.load(ctx, "customer", rid) is None
    assert reg.load(_ctx(perms=("tickets.read",)), "customer", "c1") is None
    assert reg.load(ctx, "ghost", "c1") is None
    assert reg.exists(ctx, "customer", "c1") and not reg.exists(ctx, "customer", "c9")
    # with no loader the list's reader answers
    plain = _check(_customers(), _tickets(), app_relations=(_relation(),))
    assert plain.load(ctx, "customer", "c1")["name"] == "Ada"
    assert plain.load(ctx, "customer", "nope") is None


# -- the command context --------
@pytest.fixture()
def _no_ledger(monkeypatch):
    """``execute_once`` against a dict, so these tests need no tables."""
    ledger: dict[str, tuple[str, dict]] = {}

    def fake(
        db,
        *,
        tenant_id,
        scope,
        key,
        operation,
        operation_name=None,
        fingerprint=None,
        **_,
    ):
        from types import SimpleNamespace

        slot = (str(tenant_id), scope, key)
        if slot in ledger:
            assert ledger[slot][0] == fingerprint, "same key, other request"
            return SimpleNamespace(replayed=True, result=ledger[slot][1])
        result = dict(operation(db) or {})
        ledger[slot] = (fingerprint, result)
        return SimpleNamespace(replayed=False, result=result)

    monkeypatch.setattr("dotmac_kernel.list_action.execute_once", fake)
    LOG.clear()
    return ledger


def test_a_command_is_given_the_context_with_the_viewers_permissions(
    _no_ledger,
    db,
) -> None:
    spec = _customer_list()
    ctx = _ctx(db)
    out = run_action(ctx, spec, "edit", "c1", {"name": "Ada"}, "v1", key="k1")
    assert out.record_id is None
    actor, rid, values, version, perms, key = LOG[-1]
    assert (actor, rid, values, version, key) == (
        "alice",
        "c1",
        {"name": "Ada"},
        "v1",
        "k1",
    )
    assert perms == ctx.permissions  # the command can check its own permission
    made = run_action(ctx, spec, "new", "", {"name": "Bo"}, None, key="k2")
    assert made.record_id == "new-1"  # a list action returns the new record's id


def test_a_submission_runs_once_per_key_and_refusals_answer_403_or_404(
    _no_ledger,
    db,
) -> None:
    spec = _customer_list()
    ctx = _ctx(db)
    first = run_action(ctx, spec, "edit", "c1", {"name": "Ada"}, "v1", key="k1")
    again = run_action(ctx, spec, "edit", "c1", {"name": "Ada"}, "v1", key="k1")
    assert (first.replayed, again.replayed) == (False, True)
    assert len(LOG) == 1  # the command ran once
    with pytest.raises(ActionNotFound):
        run_action(ctx, spec, "ghost", "c1", {}, "v1", key="k3")
    with pytest.raises(ActionNotFound):
        run_action(
            ctx, spec, "edit", "c9", {"name": "A"}, "v1", key="k4"
        )  # missing record
    for perms in (("customers.read",), ("customers.write",), ()):
        with pytest.raises(ActionForbidden):
            run_action(
                _ctx(perms=perms), spec, "edit", "c1", {"name": "A"}, "v1", key="k5"
            )
    with pytest.raises(ActionRefused, match="missing_key"):
        run_action(ctx, spec, "edit", "c1", {"name": "A"}, "v1", key=" ")
    with pytest.raises(ActionRefused, match="missing_version"):
        run_action(ctx, spec, "edit", "c1", {"name": "A"}, None, key="k6")
    assert len(LOG) == 1  # nothing else ran


def test_a_form_error_keeps_the_typed_values_and_a_cross_field_rule_does_too(
    _no_ledger,
    db,
) -> None:
    spec = _customer_list()
    ctx = _ctx(db)
    with pytest.raises(FieldErrors) as e:
        run_action(
            ctx, spec, "edit", "c1", {"name": "far too long a name"}, "v1", key="k1"
        )
    assert e.value.values == {"name": "far too long a name"}
    assert LOG == []

    def rule(ctx, record_id, values, expected):
        raise FieldErrors({"name": _t("x.taken", "Already used")})

    ruled = _customer_list(
        actions=(
            ActionSpec(
                "edit",
                _t("e", "Edit"),
                "customers.write",
                rule,
                fields=(ActionField("name", _t("n", "N")),),
            ),
        )
    )
    with pytest.raises(FieldErrors) as e2:
        run_action(ctx, ruled, "edit", "c1", {"name": "Ada"}, "v1", key="k2")
    assert e2.value.values == {"name": "Ada"}
    assert e2.value.errors["name"].word.message_id == "x.taken"


def test_the_bulk_runner_passes_the_context_to_each_command(db, tenant_row) -> None:
    seen: list[tuple[frozenset[str], str]] = []

    def command(ctx, record_id, values, expected_version):
        seen.append((ctx.permissions, ctx.key))
        assert ctx.db is not None and ctx.actor_id == "alice"

    spec = _customer_list(
        actions=(
            ActionSpec(
                "close",
                _t("c", "Close"),
                "customers.write",
                command,
                confirm=_t("cc", "Closes it"),
                bulk=True,
            ),
        )
    )
    ctx = ListContext(
        db=db,
        tenant_id=tenant_row.id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset({"customers.read", "customers.write"}),
        audience="staff",
    )
    key = b"k" * 32
    preview = bulk.preview_bulk(ctx, spec, "close", ["c1"], key=key)
    result = bulk.run_bulk(ctx, spec, preview.token, key=key)
    assert result.count(bulk.DONE) == 1
    assert seen and seen[0][0] == ctx.permissions and seen[0][1].endswith(":c1")


# -- the record page slot ------------------------------------
def _registry_for_slots() -> RecordRegistry:
    return _check(_customers(), _tickets(), app_relations=(_relation(),))


def _slot_app(
    slots=(("customer", "detail", "/customers/{record_id}", "customers.read"),),
    extra=None,
    handler=lambda request, kind, rid, db, tenant, party: HTMLResponse(f"{kind} {rid}"),
):
    router = APIRouter()
    for kind, name, path, permission in slots:
        record_slot(router, kind, name=name, path=path, permission=permission)
    if extra:
        router.add_api_route(extra, lambda: {"x": 1}, methods=["GET"])
    app = FastAPI()
    app.include_router(router)
    if handler is not None:
        app.state.record_page_handler = handler
    validate_record_slots(app, _registry_for_slots())
    return app


def test_a_record_is_served_by_one_plain_get_slot_found_through_effective_routes() -> (
    None
):
    app = _slot_app()
    served = [
        r
        for r in iter_effective_routes(app.routes)
        if getattr(getattr(r.original, "endpoint", None), "record_slot_kind", None)
    ]
    assert len(served) == 1  # a non-empty walk: on 0.140 a flat scan finds nothing
    assert served[0].original.endpoint.record_slot_kind == "customer"
    assert "GET" in (served[0].methods or ())


def test_each_wrong_record_slot_stops_the_start() -> None:
    good = ("customer", "detail", "/customers/{record_id}", "customers.read")
    with pytest.raises(RecordSpecError, match="exactly one"):
        _slot_app(slots=())
    with pytest.raises(RecordSpecError, match="exactly one"):
        _slot_app(
            slots=(good, ("customer", "detail", "/c2/{record_id}", "customers.read"))
        )
    with pytest.raises(RecordSpecError, match="no installed record"):
        _slot_app(slots=(good, ("ghost", "ghost", "/g/{record_id}", "customers.read")))
    with pytest.raises(RecordSpecError, match="served on route"):
        _slot_app(
            slots=(("customer", "other", "/customers/{record_id}", "customers.read"),)
        )
    with pytest.raises(RecordSpecError, match="read permission"):
        _slot_app(
            slots=(("customer", "detail", "/customers/{record_id}", "customers.write"),)
        )
    with pytest.raises(RecordSpecError, match="also serves"):
        _slot_app(extra="/customers/{record_id}")
    with pytest.raises(RecordSpecError, match="no record page handler"):
        _slot_app(handler=None)
    with pytest.raises(RecordSpecError, match="record_id"):
        record_slot(
            APIRouter(), "customer", name="detail", path="/customers", permission="x"
        )


def test_an_empty_route_walk_is_refused_not_passed() -> None:
    app = FastAPI()
    app.router.routes.clear()  # genuinely empty: nothing to check slots against
    with pytest.raises(RecordSpecError, match="no routes"):
        validate_record_slots(app, _registry_for_slots())


def test_no_records_means_an_empty_registry() -> None:
    assert not _check(_tickets())
    assert not ListRegistry()


def test_a_second_send_shows_the_first_result_even_when_the_record_moved_on(
    _no_ledger,
    db,
) -> None:
    rows = Reader([{"id": "c1", "name": "Ada", "version": "v1", "open": True}])

    def close(ctx, record_id, values, expected_version):
        rows.data[record_id]["open"] = False
        LOG.append(("closed", record_id, {}, expected_version, frozenset(), ctx.key))

    spec = _customer_list(
        reader=rows,
        actions=(
            ActionSpec(
                "close",
                _t("x.close", "Close"),
                "customers.write",
                close,
                applies_to=lambda r: r["open"],
            ),
        ),
    )
    ctx = _ctx(db)
    first = run_action(ctx, spec, "close", "c1", {}, "v1", key="once")
    second = run_action(ctx, spec, "close", "c1", {}, "v1", key="once")
    assert (first.replayed, second.replayed) == (False, True)
    assert len([x for x in LOG if x[0] == "closed"]) == 1
    # a fresh key on the now-closed record is honestly refused
    with pytest.raises(ActionRefused, match="not_applicable"):
        run_action(ctx, spec, "close", "c1", {}, "v1", key="another")


def test_bulk_runs_the_same_field_checks_as_a_single_run(db, tenant_row) -> None:
    seen: list[dict] = []

    def command(ctx, record_id, values, expected_version):
        seen.append(dict(values))

    spec = _customer_list(
        actions=(
            ActionSpec(
                "tag",
                _t("x.tag", "Tag"),
                "customers.write",
                command,
                confirm=_t("x.tag.c", "Tags them"),
                bulk=True,
                fields=(
                    ActionField("note", _t("x.f", "Note"), max_length=5),
                    ActionField("n", _t("x.n", "N"), "number", max_value=10),
                    ActionField("ok", _t("x.ok", "Ok"), "checkbox"),
                ),
            ),
        )
    )
    ctx = ListContext(
        db=db,
        tenant_id=tenant_row.id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset({"customers.read", "customers.write"}),
        audience="staff",
    )
    key = b"k" * 32
    for bad in ({"note": "toolong!"}, {"n": "11"}, {"n": "x"}, {"ghost": "1"}):
        with pytest.raises(bulk.BulkError):
            bulk.preview_bulk(ctx, spec, "tag", ["c1"], key=key, values=bad)
    with pytest.raises(bulk.BulkFieldsInvalid) as e:
        bulk.preview_bulk(
            ctx, spec, "tag", ["c1"], key=key, values={"note": "toolong!"}
        )
    assert e.value.values["note"] == "toolong!" and "note" in e.value.errors
    p = bulk.preview_bulk(ctx, spec, "tag", ["c1"], key=key, values={"n": "3"})
    bulk.run_bulk(ctx, spec, p.token, key=key)
    assert seen == [{"n": "3", "ok": "0"}]


def test_a_record_slot_is_not_shadowed_by_a_renamed_parameter() -> None:
    with pytest.raises(RecordSpecError, match="shadow"):
        _slot_app(extra="/customers/{account_id}")
    _slot_app(extra="/customers/new")  # a literal sibling is fine


def test_a_misspelt_panel_stops_the_start_and_an_optional_one_is_recorded() -> None:
    with pytest.raises(RecordSpecError, match="panel 'custmer'"):
        _check(
            _customers(record=_record(panels=("custmer",))),
            _tickets(),
            app_relations=(_relation(),),
        )
    reg = _check(
        _customers(record=_record(optional_panels=("ticket",))),
        _tickets(),
        app_relations=(_relation(),),
    )
    assert reg.left_out_tokens() == {"panel:customer.ticket"}
    with pytest.raises(RecordSpecError, match="another record kind"):
        _record(panels=("customer",))


def test_what_needs_a_switched_off_partner_is_not_offered() -> None:
    """D-2020: the partner is installed; only running it brings the button."""
    edit, new = _customer_list().actions
    section = _record().sections[0]
    manifests = (
        _customers(
            lists=(
                _customer_list(actions=(edit, replace(new, needs_module="billing"))),
            ),
            record=_record(sections=(replace(section, needs_module="billing"),)),
        ),
        ModuleManifest(code="billing", version="1"),
    )
    permissions = PermissionCatalogue.from_manifests(manifests)
    catalogues = WordingRegistry.from_manifests(manifests).catalogue_map()

    def offered(enabled: set[str]) -> tuple[bool, bool]:
        lists = validate_lists(
            manifests,
            permissions=permissions,
            catalogues=catalogues,
            enabled=enabled,
        )
        records = validate_records(
            manifests,
            lists=lists,
            permissions=permissions,
            catalogues=catalogues,
            enabled=enabled,
        )
        button = "new" in [a.code for a in lists.get("customers.list").actions]
        shown = bool(records.records()[0].sections)
        return button, shown

    assert offered({"customers"}) == (False, False)
    assert offered({"customers", "billing"}) == (True, True)  # on again
