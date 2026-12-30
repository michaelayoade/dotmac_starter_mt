"""U1: one list declaration, start-up checks, safe export and the bulk runner."""

from __future__ import annotations

import csv
import io
import threading
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum
from typing import Any

import dotmac_kernel.list_export as road
import pytest
from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.audit_record import set_audit_person, signed_in_person
from dotmac_kernel.list_export import (
    ExportForbidden,
    ExportTooLarge,
    export_list,
    original_cell,
    safe_cell,
    write_csv,
)
from dotmac_kernel.lists import (
    BULK_EACH_CAP,
    EXPORT_ROW_LIMIT,
    ActionField,
    ActionRefused,
    ActionSpec,
    FigureSpec,
    FilterSpec,
    ListContext,
    ListRegistry,
    ListSpec,
    ListSpecError,
    RecordChanged,
    TabSpec,
    VersionSpec,
    Worked,
    validate_lists,
)
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.web_surfaces import LocalizedText, WebPage, WebSurfaceContribution
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    ColumnSpec,
    EffectiveColumn,
    EffectiveColumns,
    WordingRegistry,
)
from fastapi import APIRouter
from sqlalchemy.orm import Session

from tests.unit.list_version_support import row_version

KEY = b"k" * 32
#: Where a test collects the gate's entries; per thread.
_SINK = threading.local()


def collect(audits: list | None) -> None:
    _SINK.audits = audits


@pytest.fixture(autouse=True)
def _record_exports(monkeypatch):
    """The gate's own writer, kept in a list instead of the table."""

    def record(db, tenant_id, entry) -> None:
        audits = getattr(_SINK, "audits", None)
        if audits is not None:
            audits.append(entry)

    collect(None)
    monkeypatch.setattr(road, "record_export", record)


@pytest.fixture(autouse=True)
def _restore_the_spec_registry():
    from dotmac_kernel import settings_resolver

    saved = dict(settings_resolver._REGISTRY)
    yield
    settings_resolver._REGISTRY.clear()
    settings_resolver._REGISTRY.update(saved)


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


CATALOGUE = ColumnCatalogueSpec(
    code="ticket.list",
    columns=(
        ColumnSpec("number", _t("t.number", "Number"), required=True, sortable=True),
        ColumnSpec("subject", _t("t.subject", "Subject")),
        ColumnSpec("amount", _t("t.amount", "Amount"), kind="money"),
        ColumnSpec("secret", _t("t.secret", "Secret"), exportable=False),
    ),
    default_sort="number",
)


class FakeReader:
    """One set of conditions behind page, count, ids, rows and records."""

    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self.data = {str(r["id"]): dict(r) for r in rows}

    def _match(self, query: Any) -> list[dict[str, Any]]:
        want = dict(query or {})
        return [
            r
            for _, r in sorted(self.data.items())
            if all(str(r.get(k)) == v for k, v in want.items())
        ]

    def page(self, ctx, query):
        return self._match(query)[:2]

    def count(self, ctx, query):
        return len(self._match(query))

    def ids(self, ctx, query, *, limit):
        return [str(r["id"]) for r in self._match(query)][:limit]

    def rows(self, ctx, query, *, limit):
        return self._match(query)[:limit]

    def records(self, ctx, ids):
        return {i: self.data[i] for i in ids if i in self.data}


ROWS = [
    {
        "id": f"{n:03d}",
        "number": f"T-{n}",
        "subject": f"s{n}",
        "amount": n,
        "secret": "x",
        "state": "open",
        "version": 1,
    }
    for n in range(1, 6)
]


def _cmd_factory(
    log: list[str], refuse: set[str] = frozenset(), changed: set[str] = frozenset()
):
    def command(ctx, record_id, values, expected_version):
        if record_id in refuse:
            raise ActionRefused("not_allowed_here")
        if record_id in changed:
            raise RecordChanged
        log.append(record_id)

    return command


def _spec(reader=None, actions=None, **kw) -> ListSpec:
    log: list[str] = []
    actions = (
        actions
        if actions is not None
        else (
            ActionSpec(
                "close",
                _t("a.close", "Close"),
                "ticket.close",
                _cmd_factory(log),
                confirm=_t("a.close.confirm", "Closes the ticket"),
                bulk=True,
                fields=(ActionField("reason", _t("f.reason", "Reason"), "text", True),),
            ),
        )
    )
    fields: dict[str, Any] = {
        "code": "ticket.list",
        "title": _t("l.title", "Tickets"),
        "route": "tickets",
        "read": "ticket.read",
        "columns": "ticket.list",
        "reader": reader or FakeReader(ROWS),
        "filters": (FilterSpec("state", _t("f.state", "State")),),
        "tabs": (TabSpec("open", _t("tab.open", "Open"), {"state": "open"}),),
        "actions": actions,
        "export_permission": "ticket.export",
    }
    fields.update(kw)
    if "version" not in fields:
        fields["version"] = row_version(fields["reader"])
    return ListSpec(**fields)


def _manifest(lists=(), figures=(), catalogues=(CATALOGUE,), pages=("tickets",)):
    surface = WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=tuple(WebPage(p, _t(f"p.{p}", p)) for p in pages),
    )
    return ModuleManifest(
        code="ticketing",
        version="1",
        permissions=tuple(
            PermissionSpec(c) for c in ("ticket.read", "ticket.close", "ticket.export")
        ),
        column_catalogues=tuple(catalogues),
        lists=tuple(lists),
        figures=tuple(figures),
        web_surfaces=(surface,),
    )


def _check(manifest):
    ms = (manifest,)
    return validate_lists(
        ms,
        permissions=PermissionCatalogue.from_manifests(ms),
        catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
    )


# -- start-up checks ---------------------------------------------------------
def test_a_coherent_list_and_optional_figures_pass() -> None:
    registry = _check(_manifest([_spec()]))
    assert registry.get("ticket.list").bulk_actions()[0].code == "close"
    assert (
        registry.figures() == ()
    )  # figures are optional: a list without any is complete
    assert not _check(_manifest())  # a module with no lists is complete too


def test_each_wrong_declaration_stops_the_start() -> None:
    with pytest.raises(ListSpecError, match="undeclared permission"):
        _check(_manifest([_spec(read="ghost.read")]))
    with pytest.raises(ListSpecError, match="undeclared permission"):
        _check(_manifest([_spec(export_permission="ghost.export")]))
    with pytest.raises(ListSpecError, match="route"):
        _check(_manifest([_spec()], pages=("other",)))
    with pytest.raises(ListSpecError, match="column catalogue"):
        _check(_manifest([_spec(columns="nothing")]))
    with pytest.raises(ListSpecError, match="unknown filter"):
        _check(_manifest([_spec(tabs=(TabSpec("x", _t("t", "T"), {"ghost": "1"}),))]))
    with pytest.raises(ListSpecError, match="undeclared permission"):
        ghost = ActionSpec("a", _t("a", "A"), "ghost.act", _cmd_factory([]))
        _check(_manifest([_spec(actions=(ghost,))]))
    twice = ActionSpec("a", _t("a", "A"), "ticket.close", _cmd_factory([]))
    with pytest.raises(ListSpecError, match="repeats an action"):
        _check(_manifest([_spec(actions=(twice, twice))]))
    with pytest.raises(ListSpecError, match="declared by both"):
        ListRegistry([("a", _spec()), ("b", _spec())])


def test_no_default_sort_stops_the_start() -> None:
    nosort = ColumnCatalogueSpec(code="ticket.list", columns=CATALOGUE.columns)
    with pytest.raises(ListSpecError, match="default sort"):
        _check(_manifest([_spec()], catalogues=(nosort,)))


def test_figures_are_checked_against_their_list() -> None:
    fig = FigureSpec(
        "open_tickets",
        _t("f", "Open"),
        "ticket.list",
        "ticket.read",
        "attention",
        {"state": "open"},
    )
    assert _check(_manifest([_spec()], [fig])).figures() == (fig,)
    for bad, match in [
        (
            FigureSpec("a", _t("f", "F"), "ghost.list", "ticket.read", "work"),
            "unknown list",
        ),
        (
            FigureSpec("b", _t("f", "F"), "ticket.list", "ghost.p", "work"),
            "undeclared permission",
        ),
        (
            FigureSpec(
                "c", _t("f", "F"), "ticket.list", "ticket.read", "work", {"ghost": "1"}
            ),
            "unknown filter",
        ),
        (
            FigureSpec(
                "d",
                _t("f", "F"),
                "ticket.list",
                "ticket.read",
                "performance",
                kind="amount",
                amount_column="ghost",
                period="month",
                comparison="previous_period",
            ),
            "unknown column",
        ),
    ]:
        with pytest.raises(ListSpecError, match=match):
            _check(_manifest([_spec()], [bad]))


def test_a_bulk_action_must_state_its_effect_and_a_reader_must_be_whole() -> None:
    with pytest.raises(ListSpecError, match="needs a confirm"):
        ActionSpec("a", _t("a", "A"), "p", _cmd_factory([]), bulk=True)
    with pytest.raises(ListSpecError, match="one reader"):
        _spec(reader=object())
    with pytest.raises(ListSpecError, match="only a select"):
        ActionField("x", _t("x", "X"), "text", options=(("a", _t("a", "A")),))
    assert (
        ActionSpec("a", _t("a", "A"), "p", _cmd_factory([])).bulk is False
    )  # none by default


ALL_PERMS = frozenset({"ticket.read", "ticket.close", "ticket.export"})


def _ctx(db, tenant, actor="alice", perms=ALL_PERMS) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=actor,
        actor_id=actor,
        now=datetime.now(UTC),
        permissions=frozenset(perms),
        audience="staff",
    )


def test_one_reader_serves_page_count_and_the_tabs(db, tenant_row) -> None:
    spec = _spec()
    ctx = _ctx(db, tenant_row)
    q = {"state": "open"}
    assert spec.reader.count(ctx, q) == 5
    assert len(spec.reader.page(ctx, q)) == 2
    assert spec.reader.count(ctx, spec.tabs[0].filters) == spec.reader.count(ctx, q)
    assert ctx.can("ticket.read") and not ctx.can("ghost")


# -- export ------------------------------------------------------------------
def _cols(*keys: str) -> EffectiveColumns:
    return EffectiveColumns(
        tuple(EffectiveColumn(k, k.title(), k == "number") for k in keys), "number", 25
    )


def _export(
    db,
    tenant_row,
    rows=ROWS,
    perms=("ticket.read", "ticket.export"),
    cols=("number", "subject", "amount", "secret"),
    audits=None,
    **kw,
):
    spec = _spec(reader=FakeReader(rows))
    collect(audits)
    return export_list(
        _ctx(db, tenant_row, perms=perms),
        spec,
        kw.pop("query", {}),
        catalogue=CATALOGUE,
        columns=_cols(*cols),
        filters={"state": "open"},
    )


def test_export_has_the_screens_rows_and_visible_exportable_columns(
    db, tenant_row
) -> None:
    audits: list = []
    out = _export(db, tenant_row, audits=audits, query={"state": "open"})
    parsed = list(csv.reader(io.StringIO(out.body.decode())))
    assert parsed[0] == ["Number", "Subject", "Amount"]  # `secret` is not exportable
    assert len(parsed) == 1 + 5
    assert "x" not in out.body.decode().split("\r\n", 1)[1].replace("T-", "")
    assert out.headers["Cache-Control"] == "no-store"
    assert "attachment" in out.headers["Content-Disposition"]
    assert out.row_count == 5


def test_a_column_the_viewer_cannot_see_never_leaves(db, tenant_row) -> None:
    out = _export(db, tenant_row, cols=("number", "subject"))  # amount not visible
    assert out.body.decode().splitlines()[0] == "Number,Subject"
    assert "amount" not in out.body.decode().lower()


def test_no_permission_means_no_file_and_no_audit(db, tenant_row) -> None:
    audits: list = []
    with pytest.raises(ExportForbidden):
        _export(db, tenant_row, perms=("ticket.read",), audits=audits)
    assert [a.refused for a in audits] == ["permission"]


def test_every_export_is_audited_without_the_search_text(db, tenant_row) -> None:
    audits: list = []
    _export(db, tenant_row, audits=audits, query={"state": "open"})
    (a,) = audits
    assert a.actor_id == "alice"
    assert a.list_code == "ticket.list"
    assert a.columns == ("number", "subject", "amount")
    assert a.row_count == 5
    assert "search" not in a.filters


def test_over_the_limit_is_refused_never_cut_short(db, tenant_row) -> None:
    from dotmac_kernel.settings_resolver import upsert_by_key

    upsert_by_key(
        db, EXPORT_ROW_LIMIT.domain, EXPORT_ROW_LIMIT.key, 3, tenant_id=tenant_row.id
    )
    audits: list = []
    with pytest.raises(ExportTooLarge) as err:
        _export(db, tenant_row, audits=audits)
    assert err.value.count == 5
    assert err.value.limit == 3
    assert [a.refused for a in audits] == ["limit"]


def test_formula_text_is_made_safe_and_numbers_stay_numbers() -> None:
    for text in ("=1+1", "+cmd", "-2+3x", "@SUM(A1)", " =x", "\t=x"):
        assert safe_cell(text).startswith("'")
    assert safe_cell(5) == 5
    assert safe_cell(-5) == -5
    assert safe_cell(None) == ""
    assert safe_cell("plain") == "plain"


@pytest.mark.parametrize(
    "text",
    [
        "-1+cmd|' /C calc'!A0",
        "+1+1",
        "\ufeff=1+1",
        "'=1+1",
        " \ufeff' =1+1",
        "\ufeff-2+3",
        "\ufeff@SUM(A1)",
        " -5",
        "'-5",
        " -",
        "- ",
        "--1",
        "-1,23",
        "-.5",
        "-5.",
        "-5\n",
        "-5%%",
        "-1e3",
        "-\u0661",
        "\r=x",
        "\n=x",
    ],
)
def test_formula_text_behind_marks_or_shaped_like_a_number_is_guarded(text) -> None:
    assert safe_cell(text) == "'" + text


@pytest.mark.parametrize(
    "text",
    ["-", "-5", "+5", "-12.50", "-1,234,567.89", "+2.5%", "1,000", "\ufeffplain", "'a"],
)
def test_a_lone_dash_and_a_plain_signed_number_stay(text) -> None:
    assert safe_cell(text) == text


@pytest.mark.parametrize(
    "text",
    [
        # what safe_cell marks
        *("=1+1", "+cmd", "-2+3x", "@SUM(A1)", " =x", "\t=x", "+1,23", "'=1+1", "''=1"),
        *("\ufeff=1+1", "\u200b=1", " \ufeff' =1+1", "\uff1d1+1", "'-5", " -5", "-5\n"),
        *(
            "- ",
            "--1",
            "-1,23",
            "-.5",
            "-\u0661",
            "\r=x",
            "\n=x",
            "-1+cmd|' /C calc'!A0",
        ),
        # what it leaves alone
        *("", "'", "''", "-", "-5", "+5", "-1,234,567.89", "+2.5%", "plain", "'a"),
        *("'t Hooft", "'5", "'08012345678", "\ufeffplain", "a=b", " "),
    ],
)
def test_an_exported_cell_comes_back_exactly(text) -> None:
    written = safe_cell(text)
    assert original_cell(written) == text
    rows = csv.reader(io.StringIO(write_csv(["H"], ["h"], [{"h": text}]).decode(), ""))
    assert [original_cell(cell) for cell in list(rows)[1]] == [text]


@pytest.mark.parametrize(
    "text", ["'t Hooft", "'5", "'plain", "'", "'-", "'-5", "'+2.5%"]
)
def test_an_apostrophe_that_is_not_the_mark_stays(text) -> None:
    assert original_cell(text) == text


def test_a_string_enum_is_written_as_its_value() -> None:
    class Mixed(str, Enum):
        PAID = "paid"
        BAD = "=1+1"

    class Plain(Enum):
        OPEN = "open"

    class Modern(StrEnum):
        CLOSED = "closed"

    assert safe_cell(Mixed.PAID) == "paid"
    assert safe_cell(Plain.OPEN) == "open"
    assert safe_cell(Modern.CLOSED) == "closed"
    assert safe_cell(Mixed.BAD) == "'=1+1"
    out = write_csv(["S"], ["s"], [{"s": Mixed.PAID}]).decode()
    assert out == "S\r\npaid\r\n"


def test_a_list_without_an_export_permission_cannot_be_exported(db, tenant_row) -> None:
    spec = _spec(export_permission=None)
    with pytest.raises(ExportForbidden):
        export_list(
            _ctx(db, tenant_row),
            spec,
            {},
            catalogue=CATALOGUE,
            columns=_cols("number"),
            filters={},
        )


# -- bulk --------------------------------------------------------------------
def _bulk_spec(log, refuse=frozenset(), changed=frozenset(), applies=None):
    return _spec(
        actions=(
            ActionSpec(
                "close",
                _t("a.close", "Close"),
                "ticket.close",
                _cmd_factory(log, set(refuse), set(changed)),
                confirm=_t("a.confirm", "Closes tickets"),
                bulk=True,
                applies_to=applies,
                fields=(ActionField("reason", _t("f.r", "Reason"), "text", True),),
            ),
            ActionSpec("peek", _t("a.peek", "Peek"), "ticket.read", _cmd_factory(log)),
        )
    )


def _preview(db, tenant, spec, selection, actor="alice", **kw):
    return bulk.preview_bulk(
        _ctx(db, tenant, actor, kw.pop("perms", ALL_PERMS)),
        spec,
        kw.pop("action", "close"),
        selection,
        key=KEY,
        values=kw.pop("values", {"reason": "done"}),
        **kw,
    )


def _run(db, tenant, spec, token, actor="alice", **kw):
    return bulk.run_bulk(
        _ctx(db, tenant, actor, kw.pop("perms", ALL_PERMS)),
        spec,
        token,
        key=KEY,
        **kw,
    )


def test_preview_changes_nothing_and_lists_skips_with_reasons(db, tenant_row) -> None:
    log: list[str] = []
    spec = _bulk_spec(log, applies=lambda r: r["id"] != "002")
    p = _preview(db, tenant_row, spec, ["001", "002", "003", "999"], own_ids={"003"})
    assert p.ids == ("001",)
    assert dict(p.skipped) == {
        "002": bulk.SKIP_NOT_APPLICABLE,
        "003": bulk.SKIP_OWN_ACCOUNT,
        "999": bulk.SKIP_NOT_FOUND,
    }
    assert log == []


def test_one_refusal_leaves_the_rest_done_and_reported_in_id_order(
    db, tenant_row
) -> None:
    log: list[str] = []
    spec = _bulk_spec(log, refuse={"002"}, changed={"004"})
    p = _preview(db, tenant_row, spec, ["004", "003", "002", "001"])
    result = _run(db, tenant_row, spec, p.token)
    assert [o.id for o in result.outcomes] == ["001", "002", "003", "004"]
    assert [(o.id, o.outcome) for o in result.outcomes] == [
        ("001", bulk.DONE),
        ("002", bulk.REFUSED),
        ("003", bulk.DONE),
        ("004", bulk.CHANGED),
    ]
    assert result.outcomes[1].reason == "not_allowed_here"
    assert log == ["001", "003"]


def _each_spec(log, refuse=frozenset(), fault=frozenset()):
    run = _cmd_factory(log, set(refuse), set())

    def command(ctx, record_id, values, expected_version):
        assert bulk.over_many()
        if record_id in fault:
            raise RuntimeError("a fault")
        return run(ctx, record_id, values, expected_version)

    return _spec(
        actions=(
            ActionSpec(
                "close",
                _t("a.close", "Close"),
                "ticket.close",
                command,
                confirm=_t("a.confirm", "Closes tickets"),
                bulk="each",
                works_out=lambda ctx, record_id, values: Worked(
                    rows=(("Closes", record_id),)
                ),
            ),
        )
    )


def _each(db, tenant, spec, token, **kw):
    @contextmanager
    def session():
        yield db
        db.commit()

    return bulk.run_each(
        _ctx(db, tenant, "alice", kw.pop("perms", ALL_PERMS)),
        spec,
        token,
        key=KEY,
        session=session,
        **kw,
    )


def _each_preview(db, tenant, spec, selection):
    return _preview(db, tenant, spec, selection, values={})


def test_each_row_is_shown_then_done_and_a_refusal_goes_on(db, tenant_row) -> None:
    log: list[str] = []
    spec = _each_spec(log, refuse={"002"})
    p = _each_preview(db, tenant_row, spec, ["001", "002", "003"])
    assert [i for i, _ in p.lines] == ["001", "002", "003"] and log == []
    result = _each(db, tenant_row, spec, p.token)
    assert [o.outcome for o in result.outcomes] == [
        bulk.DONE,
        bulk.REFUSED,
        bulk.DONE,
    ]
    assert log == ["001", "003"]


def test_a_fault_stops_the_rest_and_a_second_send_does_only_what_is_left(
    db, tenant_row
) -> None:
    log: list[str] = []
    fault = {"002"}
    spec = _each_spec(log, fault=fault)
    p = _each_preview(db, tenant_row, spec, ["001", "002", "003"])
    first = _each(db, tenant_row, spec, p.token)
    assert [o.outcome for o in first.outcomes] == [
        bulk.DONE,
        bulk.FAULT,
        bulk.NOT_TRIED,
    ]
    fault.clear()
    second = _each(db, tenant_row, spec, p.token)
    assert [o.outcome for o in second.outcomes] == [bulk.DONE] * 3
    assert log == ["001", "002", "003"]


def test_each_rows_own_session_asks_as_the_caller(db, tenant_row) -> None:
    me = Party(tenant_id=tenant_row.id, party_type=PartyType.person, display_name="Me")
    db.add(me)
    db.flush()
    set_audit_person(
        db,
        person_id=me.id,
        name="Me",
        tenant_id=tenant_row.id,
        party_id=me.id,
        signed_in=me,
    )
    seen: list[object] = []
    base = _each_spec([])
    inner = base.actions[0].command

    def command(ctx, record_id, values, expected_version):
        assert ctx.db is not db
        seen.append(signed_in_person(ctx.db).id)
        return inner(ctx, record_id, values, expected_version)

    spec = replace(base, actions=(replace(base.actions[0], command=command),))
    p = _each_preview(db, tenant_row, spec, ["001"])
    with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as own:

        @contextmanager
        def session():
            yield own
            own.commit()

        result = bulk.run_each(
            _ctx(db, tenant_row, "alice", ALL_PERMS),
            spec,
            p.token,
            key=KEY,
            session=session,
            context=lambda row: _ctx(row, tenant_row, "alice", ALL_PERMS),
        )
        assert [o.outcome for o in result.outcomes] == [bulk.DONE]
        assert signed_in_person(own) is None  # taken off again
    assert seen == [me.id]


def test_each_is_never_run_in_one_transaction(db, tenant_row) -> None:
    spec = _each_spec([])
    p = _each_preview(db, tenant_row, spec, ["001"])
    with pytest.raises(bulk.BulkForbidden):
        _run(db, tenant_row, spec, p.token)


def test_each_takes_no_more_than_its_own_limit_and_zero_switches_it_off(
    db, tenant_row
) -> None:
    spec = _each_spec([])
    ctx = _ctx(db, tenant_row, "alice", ALL_PERMS)
    upsert_by_key(
        db, BULK_EACH_CAP.domain, BULK_EACH_CAP.key, 0, tenant_id=ctx.tenant_id
    )
    with pytest.raises(bulk.BulkTooLarge):
        _each_preview(db, tenant_row, spec, ["001"])


def test_each_needs_the_preview() -> None:
    with pytest.raises(ListSpecError):
        ActionSpec(
            "close",
            _t("a.close", "Close"),
            "ticket.close",
            _cmd_factory([]),
            confirm=_t("a.confirm", "Closes tickets"),
            bulk="each",
        )


def test_each_record_is_checked_by_the_command_itself(db, tenant_row) -> None:
    log: list[str] = []
    spec = _bulk_spec(log, refuse={"002"})
    p = _preview(db, tenant_row, spec, ["001", "002"])
    result = _run(db, tenant_row, spec, p.token)
    assert [(o.id, o.outcome, o.reason) for o in result.outcomes] == [
        ("001", bulk.DONE, None),
        ("002", bulk.REFUSED, "not_allowed_here"),
    ]
    assert log == ["001"]


def test_the_action_permission_and_the_list_read_are_both_required(
    db, tenant_row
) -> None:
    spec = _bulk_spec([])
    for perms in (("ticket.close",), ("ticket.read",), ()):
        with pytest.raises(bulk.BulkForbidden):
            _preview(db, tenant_row, spec, ["001"], perms=perms)
    p = _preview(db, tenant_row, spec, ["001"])
    for perms in (("ticket.close",), ("ticket.read",)):  # lost since the preview
        with pytest.raises(bulk.BulkForbidden):
            _run(db, tenant_row, spec, p.token, perms=perms)


def test_the_person_is_ctx_and_nothing_else(db, tenant_row) -> None:
    import inspect

    for fn in (bulk.preview_bulk, bulk.run_bulk):
        names = set(inspect.signature(fn).parameters)
        assert not names & {"actor_id", "actor", "can", "has_permission", "tenant_id"}
    spec = _bulk_spec([])
    p = _preview(db, tenant_row, spec, ["001", "alice"])  # the person's own id
    assert dict(p.skipped).get("alice") == bulk.SKIP_NOT_FOUND
    own = _spec(reader=FakeReader([{**ROWS[0], "id": "alice"}]), actions=spec.actions)
    q = _preview(db, tenant_row, own, ["alice"])
    assert q.ids == () and dict(q.skipped) == {"alice": bulk.SKIP_OWN_ACCOUNT}


def test_the_command_runs_once_per_record_with_the_values(db, tenant_row) -> None:
    seen: list[tuple[str, dict]] = []

    def command(ctx, record_id, values, expected_version):
        seen.append((record_id, dict(values)))

    spec = _spec(
        actions=(
            ActionSpec(
                "close",
                _t("a", "A"),
                "ticket.close",
                command,
                confirm=_t("c", "C"),
                bulk=True,
                fields=(ActionField("reason", _t("f", "R"), "text"),),
            ),
        )
    )
    p = _preview(db, tenant_row, spec, ["001", "002"], values={"reason": "r"})
    _run(db, tenant_row, spec, p.token)
    assert seen == [("001", {"reason": "r"}), ("002", {"reason": "r"})]


def test_a_token_is_single_use(db, tenant_row) -> None:
    log: list[str] = []
    spec = _bulk_spec(log)
    p = _preview(db, tenant_row, spec, ["001"])
    _run(db, tenant_row, spec, p.token)
    with pytest.raises(bulk.BulkTokenUsed):
        _run(db, tenant_row, spec, p.token)
    assert log == ["001"]


def test_forged_altered_expired_or_foreign_tokens_are_refused(db, tenant_row) -> None:
    log: list[str] = []
    spec = _bulk_spec(log)
    p = _preview(db, tenant_row, spec, ["001"])
    body, mac = p.token.split(".")
    # a different first digit, always: a fixed "00" equalled the real mac 1 time in 256
    changed = ("1" if mac[0] == "0" else "0") + mac[1:]
    assert changed != mac
    for bad in (body + "." + changed, "x" + body + "." + mac, "garbage", body + "."):
        with pytest.raises(bulk.BulkTokenInvalid):
            _run(db, tenant_row, spec, bad)
    with pytest.raises(bulk.BulkTokenInvalid):  # another person
        _run(db, tenant_row, spec, p.token, actor="mallory")
    with pytest.raises(bulk.BulkTokenInvalid):  # signed with another key
        bulk.run_bulk(
            _ctx(db, tenant_row),
            spec,
            p.token,
            key=b"z" * 32,
        )
    other = _spec(code="other.list", actions=spec.actions)
    with pytest.raises(bulk.BulkTokenInvalid):  # another list
        _run(db, tenant_row, other, p.token)
    with pytest.raises(bulk.BulkTokenInvalid):  # expired
        _run(db, tenant_row, spec, p.token, now=datetime.now(UTC) + timedelta(days=1))
    assert log == []


def test_a_token_from_another_tenant_is_refused(db, tenant_row) -> None:
    from dotmac_kernel.models import Tenant

    log: list[str] = []
    spec = _bulk_spec(log)
    p = _preview(db, tenant_row, spec, ["001"])
    other = Tenant(slug="other", name="Other")
    db.add(other)
    db.flush()
    with pytest.raises(bulk.BulkTokenInvalid):
        _run(db, other, spec, p.token)
    assert log == []


def test_a_record_changed_after_the_preview_is_shown_changed_and_the_rest_run(
    db, tenant_row
) -> None:
    log: list[str] = []
    reader = FakeReader(ROWS)
    spec = _spec(reader=reader, actions=_bulk_spec(log).actions)
    p = _preview(db, tenant_row, spec, ["001", "002", "003"])
    reader.data["002"]["version"] = 2  # someone else edited it
    del reader.data["003"]  # and removed another
    result = _run(db, tenant_row, spec, p.token)
    assert [(o.id, o.outcome) for o in result.outcomes] == [
        ("001", bulk.DONE),
        ("002", bulk.CHANGED),
        ("003", bulk.CHANGED),
    ]
    assert log == ["001"]


def test_the_command_gets_the_version_the_person_saw_as_text(db, tenant_row) -> None:
    seen: list[tuple[str, object]] = []

    def command(ctx, record_id, values, expected_version):
        seen.append((record_id, expected_version))

    rows = [{**ROWS[0], "version": 7}, {**ROWS[1], "version": 8}]
    reader = FakeReader(rows)
    spec = _spec(
        reader=reader,
        actions=(
            ActionSpec(
                "close",
                _t("a", "A"),
                "ticket.close",
                command,
                confirm=_t("c", "C"),
                bulk=True,
            ),
        ),
    )
    p = _preview(db, tenant_row, spec, ["001", "002"], values={})
    reader.data["002"]["version"] = 9  # someone else changed it after the preview
    result = _run(db, tenant_row, spec, p.token)
    # the command is called for the record that is still as previewed, never for
    # the changed one, and it is given text
    assert seen == [("001", "7")]
    assert [(o.id, o.outcome) for o in result.outcomes] == [
        ("001", bulk.DONE),
        ("002", bulk.CHANGED),
    ]


def test_a_list_with_record_actions_must_declare_its_version() -> None:
    spec = _spec(version=None)
    assert spec.version is None
    with pytest.raises(ListSpecError, match="declares no version"):
        _check(_manifest([spec]))


def test_a_version_is_always_text() -> None:
    spec = _spec(version=VersionSpec(of=lambda r: r["version"], read=lambda c, i: None))
    with pytest.raises(ListSpecError, match="text"):
        spec.reader.records(None, ["001"])


def _careless(log: list[str]) -> ActionSpec:
    """A command that ignores the version it is given, as a careless one would."""

    def command(ctx, record_id, values, expected_version):
        log.append(record_id)

    return ActionSpec(
        "poke",
        _t("a.p", "Poke"),
        "ticket.close",
        command,
        confirm=_t("a.p.c", "Pokes"),
        bulk=True,
    )


def test_a_careless_command_never_accepts_a_stale_single_form(db, tenant_row) -> None:
    from dotmac_kernel.list_action import run_action

    log: list[str] = []
    reader = FakeReader(ROWS)
    spec = _spec(reader=reader, actions=(_careless(log),))
    seen = spec.reader.records(_ctx(db, tenant_row), ["001"])["001"]["version"]
    assert seen == "1" and isinstance(seen, str)
    reader.data["001"]["version"] = 2  # changed by someone else since it was shown
    with pytest.raises(RecordChanged):
        run_action(_ctx(db, tenant_row), spec, "poke", "001", {}, seen, key="form-1")
    assert log == []
    ran = run_action(_ctx(db, tenant_row), spec, "poke", "001", {}, "2", key="form-2")
    assert ran.replayed is False and log == ["001"]


def test_a_careless_command_never_accepts_a_stale_bulk_record(db, tenant_row) -> None:
    from dotmac_kernel.list_action import CHANGED, DONE, run_one

    log: list[str] = []
    reader = FakeReader(ROWS)
    spec = _spec(reader=reader, actions=(_careless(log),))
    action = spec.action("poke")
    reader.data["001"]["version"] = 5
    ctx = _ctx(db, tenant_row)
    assert run_one(ctx, spec, action, "001", {}, "1") == (CHANGED, None)
    assert run_one(ctx, spec, action, "999", {}, "1") == (CHANGED, None)
    assert log == []
    assert run_one(ctx, spec, action, "001", {}, "5") == (DONE, None)
    assert log == ["001"]


def test_the_cap_holds_and_a_selection_is_never_trimmed(db, tenant_row) -> None:
    from dotmac_kernel.lists import BULK_CAP
    from dotmac_kernel.settings_resolver import upsert_by_key

    upsert_by_key(db, BULK_CAP.domain, BULK_CAP.key, 2, tenant_id=tenant_row.id)
    spec = _bulk_spec([])
    with pytest.raises(bulk.BulkTooLarge) as err:
        bulk.select_ids(_ctx(db, tenant_row), spec, query={})
    assert err.value.count == 3 and err.value.cap == 2
    with pytest.raises(bulk.BulkTooLarge):
        _preview(db, tenant_row, spec, ["001", "002", "003"])
    assert bulk.select_ids(_ctx(db, tenant_row), spec, ids=["002", "001"]) == (
        "001",
        "002",
    )
    assert bulk.select_ids(
        _ctx(db, tenant_row), spec, query={"state": "open"}, ids=["001"]
    ) == ("001",)


def test_select_all_matching_reads_through_the_one_reader(db, tenant_row) -> None:
    spec = _bulk_spec([])
    assert bulk.select_ids(_ctx(db, tenant_row), spec, query={"number": "T-2"}) == (
        "002",
    )


def test_a_non_bulk_action_or_missing_permission_cannot_be_previewed(
    db, tenant_row
) -> None:
    spec = _bulk_spec([])
    with pytest.raises(bulk.BulkForbidden):
        _preview(db, tenant_row, spec, ["001"], action="peek")  # not declared bulk
    with pytest.raises(bulk.BulkForbidden):
        _preview(db, tenant_row, spec, ["001"], perms=())
    with pytest.raises(bulk.BulkForbidden):
        _preview(db, tenant_row, spec, ["001"], action="ghost")


def test_a_required_field_must_be_given(db, tenant_row) -> None:
    with pytest.raises(bulk.BulkFieldsInvalid) as caught:
        _preview(db, tenant_row, _bulk_spec([]), ["001"], values={})
    assert "reason" in caught.value.errors
    with pytest.raises(bulk.BulkError, match="undeclared_field"):
        _preview(
            db, tenant_row, _bulk_spec([]), ["001"], values={"reason": "r", "x": "y"}
        )


def test_an_unexpected_error_propagates_so_nothing_is_saved(db, tenant_row) -> None:
    def boom(ctx, record_id, values, expected_version):
        if record_id == "002":
            raise RuntimeError("crash")

    spec = _spec(
        actions=(
            ActionSpec(
                "close",
                _t("a", "A"),
                "ticket.close",
                boom,
                confirm=_t("c", "C"),
                bulk=True,
            ),
        )
    )
    p = _preview(db, tenant_row, spec, ["001", "002"], values={})
    with pytest.raises(RuntimeError):
        _run(db, tenant_row, spec, p.token)


def test_a_live_count_needs_no_period_but_an_amount_keeps_the_rule() -> None:
    live = FigureSpec("a", _t("f", "F"), "ticket.list", "ticket.read", "work")
    assert live.period is None and live.comparison is None
    with pytest.raises(ListSpecError, match="period"):
        FigureSpec(
            "b",
            _t("f", "F"),
            "ticket.list",
            "ticket.read",
            "performance",
            kind="amount",
            amount_column="amount",
        )
    with pytest.raises(ListSpecError, match="live count"):
        FigureSpec(
            "c", _t("f", "F"), "ticket.list", "ticket.read", "work", period="month"
        )
    ok = FigureSpec(
        "d",
        _t("f", "F"),
        "ticket.list",
        "ticket.read",
        "performance",
        kind="amount",
        amount_column="amount",
        period="month",
        comparison="previous_period",
    )
    assert ok.kind == "amount"


def test_a_figure_level_is_checked_against_the_apps_levels_at_start_up() -> None:
    from dotmac_kernel.lists import DEFAULT_FIGURE_LEVELS, FigureLevel

    assert [lv.key for lv in DEFAULT_FIGURE_LEVELS] == [
        "attention",
        "work",
        "performance",
    ]
    assert [lv.order for lv in DEFAULT_FIGURE_LEVELS] == sorted(
        lv.order for lv in DEFAULT_FIGURE_LEVELS
    )
    # creation only checks the key is well formed
    with pytest.raises(ListSpecError, match="level"):
        FigureSpec("x", _t("f", "F"), "ticket.list", "ticket.read", "Not A Key")
    ghost = FigureSpec("x", _t("f", "F"), "ticket.list", "ticket.read", "strategic")
    with pytest.raises(
        ListSpecError, match=r"figure 'x' of module 'ticketing'.*strategic"
    ):
        _check(_manifest([_spec()], [ghost]))
    # the app declares its own levels, and must keep the ones its modules use
    ms = (_manifest([_spec()], [ghost]),)
    mine = (FigureLevel("strategic", _t("lvl.s", "Strategic"), 1),)
    assert validate_lists(
        ms,
        permissions=PermissionCatalogue.from_manifests(ms),
        catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
        levels=mine,
    )
    used = FigureSpec("y", _t("f2", "F"), "ticket.list", "ticket.read", "work")
    ms = (_manifest([_spec()], [used]),)
    with pytest.raises(ListSpecError, match="keeps every level|does not declare"):
        validate_lists(
            ms,
            permissions=PermissionCatalogue.from_manifests(ms),
            catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
            levels=mine,
        )
    with pytest.raises(ListSpecError, match="twice"):
        validate_lists(
            ms,
            permissions=PermissionCatalogue.from_manifests(ms),
            catalogues=WordingRegistry.from_manifests(ms).catalogue_map(),
            levels=mine + mine,
        )


def test_export_needs_the_list_read_permission_too(db, tenant_row) -> None:
    with pytest.raises(ExportForbidden):
        _export(db, tenant_row, perms=("ticket.export",))


def test_export_checks_column_permissions_again(db, tenant_row) -> None:
    gated = ColumnCatalogueSpec(
        code="ticket.list",
        columns=(
            ColumnSpec(
                "number", _t("t.number", "Number"), required=True, sortable=True
            ),
            ColumnSpec("amount", _t("t.amount", "Amount"), permission="ticket.money"),
        ),
        default_sort="number",
    )
    out = export_list(
        _ctx(db, tenant_row),
        _spec(),
        {},
        catalogue=gated,
        columns=_cols("number", "amount"),  # the caller wrongly passed a forbidden one
        filters={},
    )
    assert out.body.decode().splitlines()[0] == "Number"
    assert "amount" not in out.body.decode().lower()
    allowed = _ctx(db, tenant_row, perms=ALL_PERMS | {"ticket.money"})
    out = export_list(
        allowed,
        _spec(),
        {},
        catalogue=gated,
        columns=_cols("number", "amount"),
        filters={},
    )
    assert out.body.decode().splitlines()[0] == "Number,Amount"


def test_export_refuses_undeclared_filters_and_audits_that_a_search_was_used(
    db, tenant_row
) -> None:
    from dotmac_kernel.list_export import ExportRefused

    audits: list = []
    collect(audits)

    def run(filters, search=None):
        return export_list(
            _ctx(db, tenant_row),
            _spec(),
            {},
            catalogue=CATALOGUE,
            columns=_cols("number"),
            filters=filters,
            search=search,
        )

    with pytest.raises(ExportRefused, match="undeclared"):
        run({"ghost": "1"})
    with pytest.raises(ExportRefused, match="undeclared"):
        run({"search": "alice@example.test"})
    assert [a.refused for a in audits] == ["filter", "filter"]
    assert "alice@example.test" not in repr(audits)
    run({"state": "open"}, search="alice@example.test")
    a = audits[-1]
    assert len(audits) == 3 and not a.refused
    assert a.searched is True
    assert "alice@example.test" not in repr(a)
    run({}, search=None)
    assert audits[-1].searched is False


def test_export_keeps_a_code_column_after_each_status_column(db, tenant_row) -> None:
    cat = ColumnCatalogueSpec(
        code="ticket.list",
        columns=(
            ColumnSpec(
                "number", _t("t.number", "Number"), required=True, sortable=True
            ),
            ColumnSpec("status", _t("t.status", "Status"), kind="status"),
        ),
        default_sort="number",
    )
    rows = [
        {
            "id": "1",
            "number": "T1",
            "status": {"label": "Closed"},
            "status_code": "open",
        }
    ]
    out = export_list(
        _ctx(db, tenant_row),
        _spec(reader=FakeReader(rows)),
        {},
        catalogue=cat,
        columns=_cols("number", "status"),
        filters={},
    )
    lines = out.body.decode().splitlines()
    assert lines[0] == "Number,Status,status_code"
    assert lines[1] == "T1,Closed,open"
