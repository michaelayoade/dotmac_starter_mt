"""The general export: declared datasets, both formats, limits, audit, expiry."""

from __future__ import annotations

import csv
import io
import subprocess
import sys
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from dotmac_durable_timers.manifest import module as timers
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files
from dotmac_kernel import (
    audit_actions,
    contributions,
    setting_domains,
    source_applications,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.datasets import LinesOf, Use
from dotmac_kernel.lists import EXPORT_ROW_LIMIT
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.tabular import (
    CellStyle,
    Check,
    Formula,
    Sheet,
    TabularRefused,
    cell_text,
    csv_bytes,
    csv_chunks,
    xlsx_bytes,
    xlsx_chunks,
)
from dotmac_reporting import (
    Dataset,
    DatasetPage,
    Viewer,
    access,
    datasets_for,
    exports,
)
from dotmac_reporting.access import install_account_source
from dotmac_reporting.contracts import ColumnType, SourceColumn, SourceFilter
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused
from dotmac_reporting.exports import (
    ADMINISTER,
    INLINE_ROWS,
    ExportArgs,
    ExportFormat,
    ExportPorts,
    ExportState,
    all_exports,
    expire_exports,
    install_export_ports,
    my_exports,
    open_export,
    read_export,
    request_export,
    run_export,
)
from dotmac_reporting.manifest import module
from reporting_support import (
    Events,
    add_person,
    add_tenant,
    plain_display,
    snapshot_session,
    tenant_session,
)
from sqlalchemy import Uuid, create_engine, literal, select, text

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
COLUMNS = (
    SourceColumn("name", label="Name"),
    SourceColumn("amount", ColumnType.MONEY, "Amount"),
    SourceColumn("note", label="Note"),
)
KEY = SourceColumn("id", private=True)


class Reader:
    """Two people, each seeing only their own rows; pages of two."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, list[dict[str, object]]] = {}
        self.extra = 0

    def _mine(self, query):
        mine = self.rows.get(query.viewer.person_id, [])
        wanted = query.filters.get("name")
        return [row for row in mine if wanted is None or row["name"] == wanted]

    def count(self, db, scope, query) -> int:
        return len(self._mine(query)) - self.extra

    def page(self, db, scope, query) -> DatasetPage:
        start = int(query.after or 0)
        rows = self._mine(query)
        nxt = start + 2
        return DatasetPage(rows[start:nxt], str(nxt) if nxt < len(rows) else None)


def _viewer(person: uuid.UUID, *permissions: str) -> Viewer:
    granted = set(permissions or ("orders.read",))
    # Who may read the orders here may also export them, unless a test says.
    if "orders.read" in granted:
        granted |= {"orders.export", "orders.lines.read", "orders.lines.export"}
    return Viewer(person, granted.__contains__, "staff")


@pytest.fixture
def world(database, tmp_path: Path, monkeypatch):
    admin_url, app_url = database
    admin, app = create_engine(admin_url), create_engine(app_url)
    tenant = add_tenant(admin, "export")
    reader = Reader()
    person = add_person(admin, tenant)
    reader.rows[person] = [
        {"id": "1", "name": "=1+1", "amount": Decimal("-5.50"), "note": "a,b\n@x\x00"},
        {"id": "2", "name": "Ada", "amount": Decimal("10"), "note": None},
        {"id": "3", "name": "Bo", "amount": Decimal("3"), "note": "  +cmd"},
    ]
    orders = ModuleManifest(
        code="orders",
        version="1.0.0",
        dependencies=("reporting",),
        datasets=(
            Dataset(
                "orders.all",
                "Orders",
                (*COLUMNS, KEY),
                "orders.read",
                reader,
                (
                    SourceFilter("name", reads=()),
                    SourceFilter("tax_search", permission="orders.tax", reads=()),
                ),
                export_permission="orders.export",
                key="id",
                order=("id",),
            ),
            Dataset(
                "orders.lines",
                "Lines",
                (
                    SourceColumn("id", private=True),
                    SourceColumn("order"),
                    SourceColumn("what"),
                ),
                "orders.lines.read",
                LineReader(),
                export_permission="orders.lines.export",
                key="id",
                order=("order", "id"),
                lines_of=LinesOf("orders.all", "order"),
            ),
        ),
    )
    monkeypatch.setattr(contributions, "_active", contributions._active)
    monkeypatch.setattr(contributions, "_datasets", contributions._datasets)
    install_contributions(
        ContributionRegistry([files, timers, module, orders]),
    )
    queued: list[dict] = []
    monkeypatch.setattr(
        exports, "enqueue_task", lambda db, **kwargs: queued.append(kwargs)
    )
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        audit_actions.AuditActionRegistry.from_manifests([module]),
    )
    monkeypatch.setattr(
        setting_domains,
        "_active_registry",
        setting_domains.SettingDomainRegistry.from_manifests([module]),
    )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    plain_display(monkeypatch)
    provider = LocalDiskStorageProvider(tmp_path)
    people = {person: _viewer(person)}
    events = Events()
    monkeypatch.setattr(
        access, "signed_in_viewer", lambda _db, _s, who, _as: people.get(who)
    )
    install_export_ports(
        ExportPorts(
            provider,
            background=True,
            events=events,
            snapshot=lambda t: snapshot_session(app, t),
        )
    )
    db = tenant_session(app, tenant)
    yield {
        "db": db,
        "scope": TenantScope(tenant),
        "person": person,
        "reader": reader,
        "provider": provider,
        "queued": queued,
        "events": events,
        "people": people,
        "admin": admin,
        "app": app,
    }
    db.close()
    install_export_ports(None)
    admin.dispose()
    app.dispose()


def _account(world) -> uuid.UUID:
    return add_person(world["admin"], world["scope"].tenant_id)


def _ask(world, file_format=ExportFormat.CSV, viewer=None, **kwargs):
    return request_export(
        world["db"],
        scope=world["scope"],
        viewer=viewer or _viewer(world["person"]),
        dataset_code="orders.all",
        file_format=file_format,
        now=NOW,
        **kwargs,
    )


def _download(world, export_id, viewer=None, now=NOW):
    target = open_export(
        world["db"],
        scope=world["scope"],
        viewer=viewer or _viewer(world["person"]),
        export_id=export_id,
        now=now,
    )
    world["db"].commit()
    return read_export(scope=world["scope"], target=target).content


def _limit(world, value: int) -> None:
    from dotmac_kernel.settings_resolver import upsert_by_key

    upsert_by_key(
        world["db"],
        INLINE_ROWS.domain,
        INLINE_ROWS.key,
        value,
        tenant_id=world["scope"].tenant_id,
    )
    world["db"].commit()


def _audit(world) -> list[tuple[str, dict]]:
    with world["admin"].connect() as conn:
        return [
            (row.action, row.details)
            for row in conn.execute(
                text(
                    "SELECT action, details FROM public.audit_events "
                    "WHERE tenant_id = :t ORDER BY occurred_at"
                ),
                {"t": world["scope"].tenant_id},
            )
        ]


def test_a_small_csv_export_is_stored_neutralised_and_audited(world) -> None:
    view = _ask(world, filters={})
    world["db"].commit()
    assert (view.state, view.row_count) == (ExportState.READY, 3)
    assert view.expires_at == NOW + timedelta(days=7)
    rows = list(csv.reader(io.StringIO(_download(world, view.id).decode(), newline="")))
    assert rows == [
        ["Name", "Amount", "Note"],
        ["'=1+1", "-5.50", "a,b\n@x "],
        ["Ada", "10", ""],
        ["Bo", "3", "'  +cmd"],
    ]
    events = _audit(world)
    assert [action for action, _ in events] == [
        "list.export",
        "reporting.export.requested",
        "reporting.export.downloaded",
    ]
    assert events[0][1]["row_count"] == 3 and events[0][1]["filters"] == {}


def test_excel_text_is_never_a_formula_and_numbers_stay_numbers(world) -> None:
    view = _ask(world, ExportFormat.XLSX)
    world["db"].commit()
    with zipfile.ZipFile(io.BytesIO(_download(world, view.id))) as book:
        assert book.testzip() is None
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    assert not sheet.findall(f".//{MAIN}f")
    rows = sheet.findall(f".//{MAIN}row")
    first = rows[1].findall(f"{MAIN}c")
    assert first[0].get("t") == "inlineStr"
    assert first[0].findtext(f"{MAIN}is/{MAIN}t") == "'=1+1"
    assert first[1].get("t") is None and first[1].findtext(f"{MAIN}v") == "-5.50"


def test_chosen_columns_and_filters_are_checked(world) -> None:
    view = _ask(world, columns=["amount"], filters={"name": "Ada"})
    world["db"].commit()
    assert _download(world, view.id) == b"Amount\r\n10\r\n"
    # Words a person typed are never kept, only that the filter was used.
    assert _audit(world)[0][1]["filters"] == {"name": ""}
    for bad in (
        {"columns": ["salary"]},
        {"columns": []},
        {"filters": {"other": "x"}},
        {"filters": {"name": ""}},
    ):
        with pytest.raises(ReportingRefused):
            _ask(world, **bad)


def test_permission_and_row_limits_follow_the_person(world) -> None:
    stranger = add_person(world["admin"], world["scope"].tenant_id)
    with pytest.raises(ReportingNotFound):
        _ask(world, viewer=_viewer(stranger, "other.read"))
    assert datasets_for(_viewer(stranger, "other.read")) == ()
    theirs = _ask(world, viewer=_viewer(stranger))
    world["db"].commit()
    assert theirs.row_count == 0
    mine = _ask(world)
    world["db"].commit()
    with pytest.raises(ReportingNotFound):
        _download(world, mine.id, viewer=_viewer(stranger))
    with pytest.raises(ReportingNotFound):  # the permission was taken away
        _download(world, mine.id, viewer=_viewer(world["person"], "other.read"))
    listed = my_exports(
        world["db"], scope=world["scope"], viewer=_viewer(world["person"])
    )
    assert [item.id for item in listed] == [mine.id]


def _run(world, export_id, now=NOW) -> None:
    run_export(
        world["db"],
        ExportArgs(export_id=export_id),
        SimpleNamespace(started_at=now),
    )
    world["db"].commit()


def test_a_large_export_is_queued_and_the_task_writes_it(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    assert view.state == ExportState.WAITING
    [queued] = world["queued"]
    assert queued["task"] == "reporting:export"
    assert queued["args"].export_id == view.id
    with pytest.raises(ReportingRefused):
        _download(world, view.id)
    world["db"].rollback()
    _run(world, view.id)
    _run(world, view.id)  # a repeat does nothing
    assert _download(world, view.id).decode().count("\r\n") == 4
    assert [a for a, _ in _audit(world)] == [
        "reporting.export.requested",
        "list.export",
        "reporting.export.completed",
        "reporting.export.downloaded",
    ]


def test_the_task_fails_an_export_whose_asker_lost_the_permission(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    world["people"][world["person"]] = _viewer(world["person"], "other.read")
    _run(world, view.id)
    listed = my_exports(
        world["db"], scope=world["scope"], viewer=_viewer(world["person"])
    )
    assert [item.state for item in listed] == [ExportState.FAILED]
    assert _audit(world)[-1][0] == "reporting.export.failed"


def test_without_a_viewer_lookup_or_above_the_largest_size_it_is_refused(
    world,
) -> None:
    _limit(world, 2)
    install_export_ports(
        ExportPorts(
            world["provider"],
            events=Events(),
            snapshot=lambda t: snapshot_session(world["app"], t),
        )
    )
    with pytest.raises(ReportingRefused):
        _ask(world)
    world["db"].rollback()


def test_filter_values_are_for_the_asker_and_an_administrator_until_expiry(
    world,
) -> None:
    _ask(world, filters={"name": "Ada"})
    world["db"].commit()
    scope, db = world["scope"], world["db"]
    boss = _viewer(_account(world), "reporting.exports.administer")
    [mine] = my_exports(db, scope=scope, viewer=_viewer(world["person"]))
    assert mine.filters == {"name": "Ada"}
    assert all_exports(db, scope=scope, viewer=boss)[0].filters == {"name": "Ada"}
    with pytest.raises(ReportingNotFound):
        all_exports(db, scope=scope, viewer=_viewer(_account(world)))
    expire_exports(db, scope=scope, now=NOW + timedelta(days=7))
    db.commit()
    assert all_exports(db, scope=scope, viewer=boss)[0].filters == {}


def test_a_count_that_understates_cannot_exceed_the_limit(world) -> None:
    _limit(world, 2)
    world["reader"].extra = 1
    with pytest.raises(ReportingRefused):
        _ask(world)
    world["db"].rollback()


def test_an_export_expires_and_its_file_is_marked_for_deletion(world) -> None:
    view = _ask(world)
    world["db"].commit()
    later = NOW + timedelta(days=7)
    with pytest.raises(ReportingRefused):
        _download(world, view.id, now=later)
    world["db"].rollback()
    assert expire_exports(world["db"], scope=world["scope"], now=NOW) == 0
    assert expire_exports(world["db"], scope=world["scope"], now=later) == 1
    world["db"].commit()
    with world["admin"].connect() as conn:
        state = conn.scalar(
            text("SELECT state FROM mod_files.stored_files WHERE tenant_id = :t"),
            {"t": world["scope"].tenant_id},
        )
    assert state == "deletion_pending"


def test_another_tenant_sees_no_export_rows(world) -> None:
    _ask(world)
    world["db"].commit()
    other = add_tenant(world["admin"], "other")
    with tenant_session(world["app"], other) as db:
        assert db.scalar(text("SELECT count(*) FROM mod_reporting.export_records")) == 0


def test_the_writers_stream_and_refuse_unknown_values() -> None:
    rows = (["x" * 100, Decimal("1"), ""] for _ in range(5000))
    assert len(list(csv_chunks(COLUMNS, rows, row_limit=5000))) > 1
    import os

    noisy = ([os.urandom(64).hex(), 1, ""] for _ in range(5000))
    assert len(list(xlsx_chunks(COLUMNS, noisy, row_limit=5000))) > 1
    for value in (1.5, object(), "x" * 40000):
        with pytest.raises(TabularRefused):
            cell_text(value)


def _parts(data: bytes) -> dict[str, ElementTree.Element]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        assert book.testzip() is None
        return {
            name: ElementTree.fromstring(book.read(name))  # noqa: S314
            for name in book.namelist()
        }


def _cells_of(sheet: ElementTree.Element) -> list[list[tuple[str, int]]]:
    out = []
    for row in sheet.iter(f"{MAIN}row"):
        cells = []
        for cell in row:
            value = cell.findtext(f"{MAIN}v")
            if value is None:
                value = cell.findtext(f"{MAIN}is/{MAIN}t") or ""
            cells.append((value, int(cell.get("s", "0"))))
        out.append(cells)
    return out


def _format_of(styles: ElementTree.Element, index: int) -> str | None:
    xf = styles.find(f"{MAIN}cellXfs")[index]
    codes = {
        n.get("numFmtId"): n.get("formatCode") for n in styles.iter(f"{MAIN}numFmt")
    }
    return codes.get(xf.get("numFmtId"))


def test_a_workbook_has_named_sheets_widths_formats_and_a_frozen_header() -> None:
    columns = (
        SourceColumn("code", label="Code"),
        SourceColumn("amount", ColumnType.MONEY, "Amount"),
        SourceColumn("due", ColumnType.DATETIME, "Due"),
    )
    moment = datetime(2026, 9, 15, 6, 0)
    first = Sheet(
        columns,
        [
            ["007", Decimal("-1234.50"), date(2026, 9, 15)],
            ["=1+1", None, moment],
        ],
        name="Invoices",
        widths={"code": 20},
        formats={"code": "@", "amount": "#,##0.00", "due": "dd/mm/yyyy"},
        header_style=CellStyle(bold=True, fill="0D9488", colour="FFFFFF", wrap=True),
        freeze_header=True,
        autofilter=True,
    )
    second = Sheet(
        columns[:1],
        [["a much longer value"]],
        name="Lines",
        header=False,
        fit_widths=(10, 48),
    )
    parts = _parts(xlsx_bytes([first, second], row_limit=3))
    styles = parts["xl/styles.xml"]
    one, two = parts["xl/worksheets/sheet1.xml"], parts["xl/worksheets/sheet2.xml"]
    assert [s.get("name") for s in parts["xl/workbook.xml"].iter(f"{MAIN}sheet")] == [
        "Invoices",
        "Lines",
    ]
    head, row, other = _cells_of(one)
    assert [v for v, _ in head] == ["Code", "Amount", "Due"]
    assert styles.find(f"{MAIN}cellXfs")[head[0][1]].get("fontId") != "0"
    assert [v for v, _ in row] == ["007", "-1234.50", "46280"]
    assert [_format_of(styles, s) for _, s in row] == ["@", "#,##0.00", "dd/mm/yyyy"]
    assert [v for v, _ in other] == ["'=1+1", "", "46280.25"]
    assert not one.findall(f".//{MAIN}f")
    assert one.find(f".//{MAIN}pane").get("state") == "frozen"
    assert one.find(f"{MAIN}autoFilter").get("ref") == "A1:C3"
    assert one.find(f"{MAIN}cols/{MAIN}col").get("width") == "20"
    assert _cells_of(two) == [[("a much longer value", 0)]]
    assert two.find(f"{MAIN}cols/{MAIN}col").get("width") == "21"
    assert two.find(f".//{MAIN}pane") is None


@pytest.mark.parametrize(
    ("value", "number"),
    [
        (Decimal("123456789012345"), True),
        (Decimal("1234567890123.45"), True),
        (Decimal("0.000001"), True),
        (Decimal("5.500000000000000000"), True),
        (Decimal("1234567890123456"), False),
        (Decimal("1234567890123.456"), False),
        (Decimal("0.1234567890123456"), False),
    ],
)
def test_a_number_excel_would_round_stays_text_with_every_digit(value, number) -> None:
    sheet = Sheet((SourceColumn("a", ColumnType.DECIMAL),), [[value]], header=False)
    data = xlsx_bytes([sheet], row_limit=1)
    [cell] = _parts(data)["xl/worksheets/sheet1.xml"].iter(f"{MAIN}c")
    if number:
        assert cell.findtext(f"{MAIN}v") == format(value, "f")
    else:
        assert cell.get("t") == "inlineStr"
        assert cell.findtext(f"{MAIN}is/{MAIN}t") == format(value, "f")


def test_a_moment_with_a_zone_keeps_it_as_text() -> None:
    columns = (SourceColumn("at", ColumnType.DATETIME),)
    values = [[datetime(2026, 1, 1, tzinfo=UTC)], [date(1899, 1, 1)]]
    data = xlsx_bytes([Sheet(columns, values, header=False)], row_limit=2)
    cells = _cells_of(_parts(data)["xl/worksheets/sheet1.xml"])
    assert cells == [[("2026-01-01T00:00:00+00:00", 0)], [("1899-01-01", 0)]]


def test_the_row_limit_refuses_across_sheets_and_never_cuts() -> None:
    columns = (SourceColumn("a"),)

    def two() -> Sheet:
        return Sheet(columns, iter([["x"], ["y"]]))

    assert xlsx_bytes([two(), two()], row_limit=4)
    assert csv_bytes(two(), row_limit=2) == b"a\r\nx\r\ny\r\n"
    with pytest.raises(TabularRefused):
        xlsx_bytes([two(), two()], row_limit=3)
    with pytest.raises(TabularRefused):
        csv_bytes(two(), row_limit=1)
    with pytest.raises(TabularRefused):
        xlsx_bytes([], row_limit=1)


def test_sheet_names_are_made_valid_and_distinct() -> None:
    columns = (SourceColumn("a"),)
    names = ["A/B:C*?[1]\\", "a-b-c---1--", "'quoted'", "", "History"]
    names += ["x" * 40, "X" * 40]
    data = xlsx_bytes([Sheet(columns, [], name=n) for n in names], row_limit=1)
    book = _parts(data)["xl/workbook.xml"]
    got = [s.get("name") for s in book.iter(f"{MAIN}sheet")]
    assert got == [
        "A-B-C---1--",
        "a-b-c---1-- (2)",
        "quoted",
        "Sheet",
        "History_",
        "x" * 31,
        "X" * 27 + " (2)",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"widths": {"z": 1}},
        {"formats": {"z": "@"}},
        {"formulas": {"z": Formula("1")}},
        {"checks": [Check(("z",))]},
        {"checks": [Check(("a",), "any")]},
        {"checks": [Check(("a",), choices=('x",INDIRECT("y")',))]},
        {"names": {"A1!": "A1:A2"}},
        {"names": {"ok": "Other!A1:A2"}},
        {"hidden": True},
        {"header_style": CellStyle(fill='"/><x')},
    ],
)
def test_a_wrong_sheet_description_is_refused(bad) -> None:
    with pytest.raises(TabularRefused):
        xlsx_bytes([Sheet((SourceColumn("a"),), [["v"]], **bad)], row_limit=1)


def test_both_formats_follow_the_kernel_text_rule() -> None:
    class State(str, Enum):
        PAID = "paid"

    values = ["-", "-5.50", "\ufeff=1+1", "-1+cmd|'x'!A0", State.PAID]
    expected = ["-", "-5.50", "'\ufeff=1+1", "'-1+cmd|'x'!A0", "paid"]
    columns = tuple(SourceColumn(f"c{i}") for i in range(len(values)))
    sheet = Sheet(columns, [values], header=False)
    text = csv_bytes(sheet, row_limit=1).decode()
    assert next(csv.reader(io.StringIO(text))) == expected
    data = xlsx_bytes([sheet], row_limit=1)
    [row] = _cells_of(_parts(data)["xl/worksheets/sheet1.xml"])
    assert [v for v, _ in row] == expected


def test_an_older_kernel_of_the_same_version_is_refused_at_import() -> None:
    code = (
        "import dotmac_kernel.list_export as rule; del rule.is_plain_number\n"
        "try:\n    import dotmac_reporting\n"
        "except ImportError as exc:\n"
        "    raise SystemExit(0 if 'negative amounts' in str(exc) else 2)\n"
        "raise SystemExit(1)"
    )
    env = {"PYTHONPATH": ":".join(p for p in sys.path if p)}
    subprocess.run(  # noqa: S603 - this interpreter, fixed text
        [sys.executable, "-c", code], check=True, env=env
    )


def _only_cells(sheet: Sheet) -> list[ElementTree.Element]:
    data = xlsx_bytes([sheet], row_limit=10)
    return list(_parts(data)["xl/worksheets/sheet1.xml"].iter(f"{MAIN}c"))


def test_fixed_choices_follow_the_cell_rule_and_refuse_control_characters() -> None:
    columns = (SourceColumn("a"),)
    choices = ("=HYPERLINK(x)", "-5", "-", "Yes")
    sheet = Sheet(columns, [], checks=[Check(("a",), choices=choices)])
    parts = _parts(xlsx_bytes([sheet], row_limit=1))
    formula = parts["xl/worksheets/sheet1.xml"].find(f".//{MAIN}formula1")
    assert formula.text == '"\'=HYPERLINK(x),-5,-,Yes"'
    for bad in ("a\x01", "a\tb", "a\nb"):
        sheet = Sheet(columns, [], checks=[Check(("a",), choices=(bad,))])
        with pytest.raises(TabularRefused):
            xlsx_bytes([sheet], row_limit=1)


def test_excel_escape_notation_in_data_stays_text() -> None:
    sheet = Sheet(
        (SourceColumn("a", label="_x0041_"),), [["_x003D_1+1"], ["_x_x0041_"]]
    )
    got = [cell.findtext(f"{MAIN}is/{MAIN}t") for cell in _only_cells(sheet)]
    assert got == ["_x005F_x0041_", "_x005F_x003D_1+1", "_x_x005F_x0041_"]


def test_a_formula_result_is_marked_and_a_number_is_a_number() -> None:
    sheet = Sheet(
        (SourceColumn("text"), SourceColumn("total", ColumnType.MONEY)),
        [["=cmd()", Decimal("-12.50")], ["_x0041_", 7]],
        header=False,
        formulas={"text": Formula("B{row}"), "total": Formula("1+{row}")},
    )
    cells = _only_cells(sheet)
    assert [c.findtext(f"{MAIN}v") for c in cells] == [
        "'=cmd()",
        "-12.50",
        "_x005F_x0041_",
        "7",
    ]
    assert [c.get("t") for c in cells] == ["str", None, "str", None]


def test_the_writers_do_not_load_the_files_module() -> None:
    code = (
        "import sys; import dotmac_reporting; sys.exit('dotmac_files' in sys.modules)"
    )
    env = {"PYTHONPATH": ":".join(p for p in sys.path if p)}
    subprocess.run(  # noqa: S603 - this interpreter, fixed text
        [sys.executable, "-c", code], check=True, env=env
    )


def test_formulas_checks_names_hidden_sheets_and_row_styles() -> None:
    lists = Sheet(
        (SourceColumn("town"),),
        [["Town"], ["Ikeja"], ["Yaba"]],
        name="Look ups",
        header=False,
        hidden=True,
        names={"towns": "A2:A3"},
    )
    data = Sheet(
        (SourceColumn("town"), SourceColumn("code")),
        [["Ikeja", "I"], ["=1+1", None]],
        name="Data",
        formulas={"code": Formula('IF($A{row}="","",LEFT($A{row},1))')},
        style=lambda row, column: CellStyle(fill="DCFCE7") if row == 0 else None,
        checks=[
            Check(("town",), formula=Formula("towns"), rows=(2, 9)),
            Check(("code",), choices=("I", "Y"), rows=(2, 9)),
        ],
    )
    parts = _parts(xlsx_bytes([lists, data], row_limit=5))
    book, sheet = parts["xl/workbook.xml"], parts["xl/worksheets/sheet2.xml"]
    first = next(book.iter(f"{MAIN}sheet"))
    assert first.get("state") == "hidden"
    assert book.find(f"{MAIN}bookViews/{MAIN}workbookView").get("activeTab") == "1"
    assert book.findtext(f"{MAIN}definedNames/{MAIN}definedName") == (
        "'Look ups'!$A$2:$A$3"
    )
    assert [f.text for f in sheet.iter(f"{MAIN}f")] == [
        'IF($A2="","",LEFT($A2,1))',
        'IF($A3="","",LEFT($A3,1))',
    ]
    rows = _cells_of(sheet)
    assert [value for value, _ in rows[2]] == ["'=1+1", ""]
    assert rows[1][0][1] and not rows[2][0][1]
    checks = list(sheet.iter(f"{MAIN}dataValidation"))
    assert [c.get("sqref") for c in checks] == ["A2:A9", "B2:B9"]
    assert [c.findtext(f"{MAIN}formula1") for c in checks] == ["towns", '"I,Y"']


def test_a_formula_in_a_row_is_refused() -> None:
    sheet = Sheet((SourceColumn("a"),), [[Formula("1+1")]])
    for write in (xlsx_bytes, lambda s, **kw: csv_bytes(s[0], **kw)):
        with pytest.raises(TabularRefused):
            write([sheet], row_limit=1)


def test_a_phone_number_is_unmarked_and_excel_keeps_it_as_text() -> None:
    sheet = Sheet((SourceColumn("phone"),), [["+2348012345678"]], header=False)
    assert csv_bytes(sheet, row_limit=1) == b"+2348012345678\r\n"
    data = xlsx_bytes([sheet], row_limit=1)
    [cell] = _parts(data)["xl/worksheets/sheet1.xml"].iter(f"{MAIN}c")
    assert cell.get("t") == "inlineStr"
    assert cell.findtext(f"{MAIN}is/{MAIN}t") == "+2348012345678"


def _listed(world):
    [item] = my_exports(
        world["db"], scope=world["scope"], viewer=_viewer(world["person"])
    )
    return item


def _stored(world, tmp_path: Path) -> list[Path]:
    return [path for path in tmp_path.rglob("*") if path.is_file()]


@pytest.mark.parametrize("file_format", [ExportFormat.CSV, ExportFormat.XLSX])
def test_a_queued_export_from_a_reader_that_ends_early_is_failed(
    world, tmp_path: Path, file_format
) -> None:
    _limit(world, 1)
    view = _ask(world, file_format)
    world["db"].commit()
    page = world["reader"].page
    world["reader"].page = lambda *a: DatasetPage(page(*a).rows, None)
    _run(world, view.id)
    item = _listed(world)
    assert item.state == ExportState.FAILED and "records changed" in item.note
    assert _stored(world, tmp_path) == []
    assert _audit(world)[-1][0] == "reporting.export.failed"
    with pytest.raises(ReportingRefused):
        _download(world, view.id)
    world["db"].rollback()


class TableReader:
    """Reads a real table, two rows a page, and lets a test change the table
    after the first page has been read."""

    def __init__(self, admin) -> None:
        self.admin = admin
        self.meanwhile = lambda: None
        self.run("DROP TABLE IF EXISTS public.export_probe")
        self.run("CREATE TABLE public.export_probe (n serial PRIMARY KEY, name text)")
        self.run("GRANT SELECT ON public.export_probe TO app_user")
        self.run("INSERT INTO public.export_probe (name) VALUES ('a'), ('b'), ('c')")

    def run(self, statement: str) -> None:
        with self.admin.begin() as connection:
            connection.execute(text(statement))

    def count(self, db, scope, query) -> int:
        return db.scalar(text("SELECT count(*) FROM public.export_probe"))

    def page(self, db, scope, query) -> DatasetPage:
        rows = db.execute(
            text(
                "SELECT n, name FROM public.export_probe WHERE n > :n "
                "ORDER BY n LIMIT 2"
            ),
            {"n": int(query.after or 0)},
        ).all()
        if query.after is None:
            self.meanwhile()
        more = len(rows) == 2
        return DatasetPage(
            [
                {"id": str(r.n), "name": r.name, "amount": Decimal("1"), "note": None}
                for r in rows
            ],
            str(rows[-1].n) if more else None,
        )


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("file_format", [ExportFormat.CSV, ExportFormat.XLSX])
@pytest.mark.parametrize(
    "change",
    [
        "INSERT INTO public.export_probe (name) VALUES ('late')",
        "WITH gone AS (DELETE FROM public.export_probe WHERE name = 'c') "
        "INSERT INTO public.export_probe (name) VALUES ('late')",
    ],
    ids=["added", "deleted-and-added"],
)
def test_changes_while_the_file_is_written_neither_fail_nor_enter_it(
    world, queued, file_format, change
) -> None:
    table = TableReader(world["admin"])
    table.meanwhile = lambda: table.run(change)
    world["reader"].count, world["reader"].page = table.count, table.page
    if queued:
        _limit(world, 1)
    view = _ask(world, file_format)
    world["db"].commit()
    if queued:
        _run(world, view.id)
    assert (_listed(world).state, _listed(world).row_count) == (ExportState.READY, 3)
    if file_format == ExportFormat.CSV:
        body = _download(world, view.id).decode("utf-8-sig")
        assert [line.split(",")[0] for line in body.split()[1:]] == ["a", "b", "c"]


def test_rows_read_outside_a_snapshot_are_refused(world, tmp_path: Path) -> None:
    from contextlib import nullcontext

    install_export_ports(
        ExportPorts(
            world["provider"],
            events=Events(),
            snapshot=lambda _t: nullcontext(world["db"]),
        )
    )
    with pytest.raises(ReportingRefused, match="need a snapshot"):
        _ask(world)
    world["db"].rollback()
    assert _stored(world, tmp_path) == []


@pytest.mark.parametrize("tenant", ["none", "another"])
def test_a_snapshot_of_no_or_another_tenant_is_refused(
    world, tmp_path: Path, tenant
) -> None:
    """Through the kernel's runtime, as an app builds the port."""
    runtime = DatabaseRuntime(engine=world["app"])

    @contextmanager
    def snapshot(_tenant):
        with runtime.readonly_session() as db:
            if tenant == "none":
                yield db
            else:
                with runtime.tenant_scope(db, uuid.uuid4()):
                    yield db

    install_export_ports(
        ExportPorts(world["provider"], events=Events(), snapshot=snapshot)
    )
    why = "no tenant" if tenant == "none" else "another tenant"
    with pytest.raises(ReportingRefused, match=why):
        _ask(world)
    world["db"].rollback()
    assert _stored(world, tmp_path) == []


def test_the_runtimes_snapshot_of_the_tenant_makes_the_file(world) -> None:
    runtime = DatabaseRuntime(engine=world["app"])

    @contextmanager
    def snapshot(tenant):
        with runtime.readonly_session() as db, runtime.tenant_scope(db, tenant):
            yield db

    install_export_ports(
        ExportPorts(world["provider"], events=Events(), snapshot=snapshot)
    )
    assert (_ask(world).state, _ask(world).row_count) == (ExportState.READY, 3)


def test_an_account_that_is_no_party_exports_as_itself(world) -> None:
    account = uuid.uuid4()
    world["reader"].rows[account] = world["reader"].rows[world["person"]]
    with pytest.raises(ReportingNotFound):
        _ask(world, viewer=_viewer(account))
    install_account_source(lambda _scope: select(literal(account, Uuid())))
    try:
        view = _ask(world, viewer=_viewer(account))
        assert (view.state, view.requested_by) == (ExportState.READY, account)
        last = world["db"].execute(
            text(
                "SELECT actor_id, actor_party_id FROM audit_events "
                "ORDER BY occurred_at DESC, id LIMIT 1"
            )
        )
        assert last.one() == (str(account), None)
    finally:
        install_account_source(None)


def test_a_direct_export_missing_rows_is_refused(world, tmp_path: Path) -> None:
    page = world["reader"].page
    world["reader"].page = lambda *a: DatasetPage(page(*a).rows, None)
    with pytest.raises(ReportingRefused, match="records changed"):
        _ask(world)
    world["db"].rollback()
    assert _stored(world, tmp_path) == []


@pytest.mark.parametrize("file_format", [ExportFormat.CSV, ExportFormat.XLSX])
def test_the_count_at_writing_is_what_counts_up_to_the_limit(
    world, file_format
) -> None:
    from dotmac_kernel.settings_resolver import upsert_by_key

    _limit(world, 1)
    upsert_by_key(
        world["db"],
        EXPORT_ROW_LIMIT.domain,
        EXPORT_ROW_LIMIT.key,
        4,
        tenant_id=world["scope"].tenant_id,
    )
    mine = world["reader"].rows[world["person"]]
    more = {"id": "4", "name": "Cy", "amount": Decimal("1"), "note": None}
    exact, over = _ask(world, file_format), _ask(world, file_format)
    world["db"].commit()
    mine.append(more)  # added between the request and the job
    _run(world, exact.id)
    mine.append({**more, "id": "5"})
    _run(world, over.id)
    found = {
        item.id: item
        for item in my_exports(
            world["db"], scope=world["scope"], viewer=_viewer(world["person"])
        )
    }
    assert (found[exact.id].state, found[exact.id].row_count) == (
        ExportState.READY,
        4,
    )
    assert found[over.id].state == ExportState.FAILED
    assert "5 rows is more than the 4" in found[over.id].note


def test_a_private_column_is_exported_only_when_picked(world) -> None:
    default = _ask(world)
    picked = _ask(world, columns=["name", "id"])
    world["db"].commit()
    assert default.columns == ("name", "amount", "note")
    assert picked.columns == ("name", "id")


def test_a_protected_filter_is_listed_only_to_who_holds_its_right(world) -> None:
    holder = _viewer(world["person"], "orders.read", "orders.tax")
    view = _ask(world, viewer=holder, filters={"name": "Ada", "tax_search": "TIN-1"})
    world["db"].commit()
    assert view.filters == {"name": "Ada", "tax_search": "TIN-1"}
    boss = _account(world)

    def listed(viewer):
        found = all_exports(world["db"], scope=world["scope"], viewer=viewer)
        return [item.filters for item in found]

    assert listed(_viewer(boss, ADMINISTER)) == [{"name": "Ada"}]
    assert listed(_viewer(boss, ADMINISTER, "orders.tax")) == [view.filters]
    [own] = my_exports(
        world["db"], scope=world["scope"], viewer=_viewer(world["person"])
    )
    assert own.filters == {"name": "Ada"}


def test_of_data_that_is_gone_no_filter_is_told(world, monkeypatch) -> None:
    _ask(world, filters={"name": "Ada"})
    world["db"].commit()
    boss = _account(world)
    monkeypatch.setattr(exports, "find_dataset", lambda _code: None)
    [theirs] = all_exports(
        world["db"], scope=world["scope"], viewer=_viewer(boss, ADMINISTER)
    )
    [own] = my_exports(
        world["db"], scope=world["scope"], viewer=_viewer(world["person"])
    )
    assert theirs.filters == {} and own.filters == {}


# Rights, limits, runs that end badly, messages and lines.


def _refusals(world) -> list[str]:
    return [d["refused"] for a, d in _audit(world) if "refused" in d]


def _reader_only(person) -> Viewer:
    return Viewer(person, {"orders.read"}.__contains__, "staff")


def test_the_export_right_is_asked_at_the_request(world) -> None:
    with pytest.raises(ReportingRefused):
        _ask(world, viewer=_reader_only(world["person"]))
    # The refusal's line is kept by a caller that commits.
    world["db"].commit()
    assert _refusals(world) == ["permission"]


def test_the_export_right_is_asked_again_at_the_run(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    world["people"][world["person"]] = _reader_only(world["person"])
    _run(world, view.id)
    assert _listed(world).state == ExportState.FAILED


def test_the_export_right_is_asked_again_at_the_download(world) -> None:
    view = _ask(world)
    world["db"].commit()
    with pytest.raises(ReportingRefused):
        _download(world, view.id, viewer=_reader_only(world["person"]))


def test_the_kernels_row_limit_refuses_the_request(world) -> None:
    from dotmac_kernel.settings_resolver import upsert_by_key

    upsert_by_key(
        world["db"],
        EXPORT_ROW_LIMIT.domain,
        EXPORT_ROW_LIMIT.key,
        2,
        tenant_id=world["scope"].tenant_id,
    )
    world["db"].commit()
    with pytest.raises(ReportingRefused, match="3 rows is more than the 2"):
        _ask(world)
    world["db"].commit()
    assert _refusals(world) == ["limit"]


def test_a_run_that_ends_without_an_answer_leaves_nothing_waiting(world) -> None:
    from dotmac_kernel.jobs import RunFailed

    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    ended = RunFailed(
        run_id=uuid.uuid4(),
        args={"export_id": str(view.id)},
        status="failed",
        error_type="TimeLimitExceeded",
        started=True,
    )
    for _ in range(2):  # a repeat does nothing
        exports.export_failed(world["db"], ended, SimpleNamespace(started_at=NOW))
        world["db"].commit()
    item = _listed(world)
    assert (item.state, "stopped" in item.note) == (ExportState.FAILED, True)
    assert [name for name, _ in world["events"].seen] == ["reporting.export_failed.v1"]
    task = next(t for t in module.tasks if t.code == "export")
    assert task.on_failed == "export_failed"


def test_a_queued_export_tells_that_it_is_ready(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    assert world["events"].seen == []
    _run(world, view.id)
    assert world["events"].seen == [
        (
            "reporting.export_ready.v1",
            {"export_id": str(view.id), "person_id": str(world["person"])},
        )
    ]


def test_a_message_that_cannot_be_sent_keeps_the_file(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()

    def broken(*_args):
        raise RuntimeError("secret words")

    world["events"].emit = broken
    _run(world, view.id)
    assert _listed(world).state == ExportState.READY
    assert _audit(world)[-1][1]["message"] == "not sent"
    assert "secret words" not in str(_audit(world))


def test_a_queued_export_that_reads_no_record_is_failed(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    world["reader"].rows[world["person"]] = []
    _run(world, view.id)
    item = _listed(world)
    assert (item.state, "no record" in item.note) == (ExportState.FAILED, True)


def test_the_stored_file_may_hold_every_row_the_limit_allows(world) -> None:
    from dotmac_files.uses import file_policy

    policy = file_policy(world["db"], scope=world["scope"], use_code="reporting.export")
    assert policy.csv.max_rows > EXPORT_ROW_LIMIT.max_value


@pytest.mark.parametrize("queued", [False, True])
def test_records_and_their_lines_are_one_file(world, queued) -> None:
    from dotmac_reporting.exports import PartRequest

    if not queued:  # without a viewer lookup nothing is queued
        install_export_ports(
            ExportPorts(
                world["provider"],
                events=world["events"],
                snapshot=lambda t: snapshot_session(world["app"], t),
            )
        )
    view = _ask(world, columns=["name"], parts=[PartRequest("orders.lines")])
    world["db"].commit()
    assert view.state == (ExportState.WAITING if queued else ExportState.READY)
    if queued:
        _run(world, view.id)
    body = _download(world, view.id).decode()
    assert body.split("\r\n")[4:] == ["", "order,what", "2,pen", ""]
    with pytest.raises(ReportingRefused):  # the lines are no longer theirs
        _download(
            world,
            view.id,
            viewer=Viewer(
                world["person"],
                {"orders.read", "orders.export"}.__contains__,
                "staff",
            ),
        )


class LineReader:
    def _theirs(self, query):
        return [
            r
            for r in [{"id": "a", "order": "2", "what": "pen"}]
            if r["order"] in query.owners
        ]

    def count(self, db, scope, query) -> int:
        return len(self._theirs(query))

    def page(self, db, scope, query) -> DatasetPage:
        return DatasetPage(self._theirs(query))


def _lose_the_mark(world, name: str) -> None:
    """The data object is declared again, ``name`` no longer marked for files."""
    data = next(d for d in contributions._datasets if d.code == "orders.all")
    reader = world["reader"]
    reader.enforces_uses = True
    columns = tuple(
        replace(c, uses=Use.LIST if c.name == name else Use.FILE | Use.FILTER)
        for c in data.columns
    )
    again = replace(data, columns=columns)
    contributions._datasets = tuple(
        again if d.code == data.code else d for d in contributions._datasets
    )


def test_an_unmarked_field_is_in_no_background_file(world) -> None:
    _limit(world, 2)
    named = _ask(world, columns=["name", "note"])
    world["db"].commit()
    _lose_the_mark(world, "note")
    _run(world, named.id)
    item = _listed(world)
    assert (item.state, "not marked for files" in item.note) == (
        ExportState.FAILED,
        True,
    )
    with pytest.raises(ReportingRefused, match="not marked for files"):
        _ask(world, columns=["name", "note"])
    world["db"].commit()
    default = _ask(world)
    world["db"].commit()
    _run(world, default.id)
    assert default.columns == ("name", "amount")
    assert "cmd" not in _download(world, default.id).decode()


def test_a_stored_file_is_not_handed_out_once_a_field_loses_its_mark(world) -> None:
    view = _ask(world)
    world["db"].commit()
    _lose_the_mark(world, "note")
    with pytest.raises(ReportingRefused, match="'note' is not marked for files"):
        _download(world, view.id)


def _customer(person) -> Viewer:
    held = {"orders.read", "orders.export"}
    return Viewer(person, held.__contains__, "customer")


def test_a_file_is_not_asked_for_by_one_who_is_not_staff(world) -> None:
    with pytest.raises(ReportingRefused, match="own people"):
        _ask(world, viewer=_customer(world["person"]))
    world["db"].commit()
    assert _refusals(world) == ["permission"]


def test_a_waiting_file_is_not_written_for_another_audience(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    world["people"][world["person"]] = _customer(world["person"])
    _run(world, view.id)
    assert _listed(world).state == ExportState.FAILED


def test_a_stored_file_is_not_handed_to_another_audience(world) -> None:
    view = _ask(world)
    world["db"].commit()
    with pytest.raises(ReportingRefused, match="own people"):
        _download(world, view.id, viewer=_customer(world["person"]))


def test_a_report_takes_no_field_unmarked_for_files(world) -> None:
    from dotmac_reporting.figures import ReportShape, Total, run_report

    def report(shape):
        return run_report(
            world["db"],
            scope=world["scope"],
            viewer=_viewer(world["person"]),
            shape=shape,
            now=NOW,
        )

    _lose_the_mark(world, "note")
    for shape in (
        ReportShape("orders.all", group_by=("note",)),
        ReportShape("orders.all", totals=(Total("note"),)),
    ):
        with pytest.raises(ReportingRefused, match="'note' is not marked for files"):
            report(shape)


def test_the_layout_page_offers_only_fields_marked_for_files() -> None:
    from types import SimpleNamespace

    from dotmac_reporting.layouts_web import _offered

    names = ("name", "note")
    target = SimpleNamespace(
        fields=[SimpleNamespace(name=n) for n in names],
        dataset=SimpleNamespace(allows=lambda name, use: name != "note"),
    )
    assert _offered(target, {}) == ["name"]
    # a saved layout that names it still shows it, so it is not dropped unsaid
    named = {"columns": [{"sources": [{"field": "note"}]}]}
    assert _offered(target, named) == ["name", "note"]
    # a file feed has no marks
    feed = SimpleNamespace(fields=target.fields, dataset=None)
    assert _offered(feed, {}) == list(names)


def _redeclare(world, **changes) -> None:
    data = next(d for d in contributions._datasets if d.code == "orders.all")
    again = replace(data, **changes)
    contributions._datasets = tuple(
        again if d.code == data.code else d for d in contributions._datasets
    )


def _by_person(world, right: str) -> None:
    """Somebody who does not hold ``right`` sees the first row only."""
    reader = world["reader"]
    mine = reader._mine

    def seen(query):
        rows = mine(query)
        return rows if query.viewer.holds(right) else rows[:1]

    reader._mine = seen


def _sees_all(world) -> Viewer:
    viewer = _viewer(world["person"], "orders.read", "orders.all")
    world["people"][world["person"]] = viewer
    return viewer


@pytest.mark.parametrize("queued", [False, True])
def test_a_file_holds_what_its_maker_sees_with_and_without_see_all(
    world, queued
) -> None:
    _redeclare(world, sees_all="orders.all")
    _by_person(world, "orders.all")
    _limit(world, 0 if queued else 50)
    for viewer, rows in ((_sees_all(world), 3), (_viewer(world["person"]), 1)):
        world["people"][world["person"]] = viewer
        view = _ask(world, viewer=viewer)
        world["db"].commit()
        if queued:
            _run(world, view.id)
        content = _download(world, view.id, viewer=viewer).decode("utf-8-sig")
        assert len(list(csv.reader(io.StringIO(content)))) == rows + 1


def test_a_file_of_everybody_is_not_handed_out_without_see_all(world) -> None:
    _redeclare(world, sees_all="orders.all")
    _by_person(world, "orders.all")
    view = _ask(world, viewer=_sees_all(world))
    world["db"].commit()
    with pytest.raises(ReportingRefused, match="no longer"):
        _download(world, view.id)
    world["db"].commit()
    assert _download(world, view.id, viewer=_sees_all(world))


@pytest.mark.parametrize("queued", [False, True])
def test_a_money_file_that_is_not_what_the_screen_shows_is_refused(
    world, tmp_path: Path, queued
) -> None:
    # a right no data names: the screen's viewer holds it, the file's context not
    _by_person(world, "orders.unnamed")
    viewer = _viewer(world["person"], "orders.read", "orders.unnamed")
    world["people"][world["person"]] = viewer
    _limit(world, 0 if queued else 50)
    if queued:
        view = _ask(world, viewer=viewer)
        world["db"].commit()
        _run(world, view.id)
        item = _listed(world)
        assert (item.state, "what you see" in item.note) == (ExportState.FAILED, True)
    else:
        with pytest.raises(ReportingRefused, match="what you see"):
            _ask(world, viewer=viewer)
    assert not _stored(world, tmp_path)


def test_a_filter_value_of_the_wrong_kind_is_a_refusal_with_its_line(world) -> None:
    from dotmac_kernel.dataset_query import QueryRefused

    def refuse(db, scope, query):
        raise QueryRefused("not a number")

    world["reader"].count = refuse
    with pytest.raises(ReportingRefused, match="offers"):
        _ask(world, filters={"name": "x"})
    world["db"].commit()
    assert _refusals(world) == ["filter"]


def test_a_harmless_filter_value_is_recorded_and_a_private_one_is_not(world) -> None:
    _ask(world, filters={"name": "Ada"})
    data = next(d for d in contributions._datasets if d.code == "orders.all")
    _redeclare(
        world,
        columns=tuple(
            replace(c, private=True) if c.name == "name" else c for c in data.columns
        ),
    )
    _ask(world, filters={"name": "Ada"}, columns=["amount"])
    world["db"].commit()
    recorded = [d["filters"] for a, d in _audit(world) if a == "list.export"]
    assert sorted(f["name"] for f in recorded) == ["", "Ada"]


def test_a_switched_off_person_gets_no_queued_file(world) -> None:
    _limit(world, 2)
    view = _ask(world)
    world["db"].commit()
    other = _account(world)
    install_account_source(lambda _scope: select(literal(other, Uuid())))
    try:
        _run(world, view.id)
    finally:
        install_account_source(None)
    assert _listed(world).state == ExportState.FAILED


def test_the_audience_of_the_request_is_asked_again_at_the_download(world) -> None:
    view = _ask(world)
    world["db"].commit()
    with world["admin"].begin() as connection:
        connection.execute(
            text(
                "UPDATE mod_reporting.export_records SET audience = 'customer' "
                "WHERE id = :id"
            ),
            {"id": view.id},
        )
    world["db"].expire_all()
    with pytest.raises(ReportingRefused, match="own people"):
        _download(world, view.id)


def test_a_record_pointed_at_an_import_upload_gives_no_file(world) -> None:
    """A login that may change export records must not be able to hand out a
    file of another use through the download."""
    upload, view = _ask(world), _ask(world)
    world["db"].commit()
    with world["admin"].begin() as connection:
        ids = {"upload": upload.id, "view": view.id}
        connection.execute(
            text(
                "UPDATE mod_files.stored_files SET use_code = 'imports.upload' "
                "WHERE id = (SELECT file_ref::uuid FROM mod_reporting.export_records "
                "WHERE id = :upload)"
            ),
            ids,
        )
        connection.execute(
            text(
                "UPDATE mod_reporting.export_records SET file_ref = (SELECT file_ref "
                "FROM mod_reporting.export_records WHERE id = :upload) "
                "WHERE id = :view"
            ),
            ids,
        )
    world["db"].expire_all()
    with pytest.raises(ReportingRefused, match="not an export file"):
        _download(world, view.id)
    world["db"].commit()
    assert "content" in _refusals(world)
