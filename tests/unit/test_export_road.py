"""The one export road: CSV, Excel and fixed files all go through the right, the
row limit and an audit entry, and a cut-off file never looks complete."""

from __future__ import annotations

import contextlib
import csv
import io
import threading
import tracemalloc
import types
import uuid
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from xml.etree import ElementTree

import dotmac_kernel.list_export as road
import pytest
from dotmac_kernel.datasets import ColumnType, SourceColumn
from dotmac_kernel.lists import EXPORT_ROW_LIMIT
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from tests.unit import test_lists_contract as base

_restore = base._restore_the_spec_registry
_record = base._record_exports
REAL_RECORD = road.record_export
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CATALOGUE = ColumnCatalogueSpec(
    code="ticket.list",
    columns=(
        ColumnSpec(
            "number", base._t("t.number", "Number"), required=True, sortable=True
        ),
        ColumnSpec("subject", base._t("t.subject", "Subject")),
        ColumnSpec("amount", base._t("t.amount", "Amount"), kind="money"),
        ColumnSpec("due", base._t("t.due", "Due"), kind="date"),
    ),
    default_sort="number",
)
ROWS = [
    {
        "id": "1",
        "number": "0001234567",
        "subject": '=HYPERLINK("x")',
        "amount": Decimal("1234567.89"),
        "due": date(2026, 12, 24),
        "state": "open",
    },
    {
        "id": "2",
        "number": "0002",
        "subject": "Ọláyọ̀ paid ₦5,000.05 — ñ",
        "amount": Decimal("-0.01"),
        "due": None,
        "state": "open",
    },
]


def run(db, tenant, rows=ROWS, perms=base.ALL_PERMS, audits=None, **kw):
    base.collect(audits)
    return road.export_list(
        base._ctx(db, tenant, perms=perms),
        base._spec(reader=base.FakeReader(rows)),
        {},
        catalogue=CATALOGUE,
        columns=base._cols("number", "subject", "amount", "due"),
        filters=kw.pop("filters", {}),
        **kw,
    )


def set_limit(db, tenant, value):
    from dotmac_kernel.settings_resolver import upsert_by_key

    upsert_by_key(
        db, EXPORT_ROW_LIMIT.domain, EXPORT_ROW_LIMIT.key, value, tenant_id=tenant.id
    )


def sheet_rows(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        assert book.testzip() is None
        root = ElementTree.fromstring(  # noqa: S314 - this test wrote the file
            book.read("xl/worksheets/sheet1.xml")
        )
    out = []
    for row in root.iter(f"{MAIN}row"):
        cells = []
        for cell in row.iter(f"{MAIN}c"):
            assert cell.find(f"{MAIN}f") is None  # data never becomes a formula
            text = cell.findtext(f"{MAIN}is/{MAIN}t")
            kind = "text" if text is not None else "number"
            if text is None:
                text = cell.findtext(f"{MAIN}v")
            cells.append((text, kind))
        out.append(cells)
    return out


def test_excel_goes_through_the_same_road(db, tenant_row) -> None:
    audits: list = []
    out = run(db, tenant_row, file_format="xlsx", audits=audits)
    assert out.filename == "ticket.list.xlsx"
    assert out.headers["Content-Type"].endswith("spreadsheetml.sheet")
    assert out.headers["Cache-Control"] == "no-store"
    header, first, second = sheet_rows(out.body)
    assert [v for v, _ in header] == ["Number", "Subject", "Amount", "Due"]
    assert first[0] == ("0001234567", "text")  # an account number keeps its zeros
    assert first[1] == ('\'=HYPERLINK("x")', "text")
    assert first[2] == ("1234567.89", "number")  # to the kobo
    assert first[3][1] == "number"  # a real date
    assert second[1] == ("Ọláyọ̀ paid ₦5,000.05 — ñ", "text")
    assert second[2] == ("-0.01", "number")
    (entry,) = audits
    assert (entry.file_format, entry.row_count, entry.refused) == ("xlsx", 2, "")


def test_csv_keeps_unicode_and_takes_a_separator_and_a_mark(db, tenant_row) -> None:
    plain = run(db, tenant_row)
    for mark in (";", "\t", "|"):
        out = run(db, tenant_row, delimiter=mark, bom=True)
        assert out.body.startswith(b"\xef\xbb\xbf")
        rows = list(
            csv.reader(io.StringIO(out.body.decode("utf-8-sig")), delimiter=mark)
        )
        assert rows == list(csv.reader(io.StringIO(plain.body.decode())))
    assert rows[1][1] == '\'=HYPERLINK("x")'
    assert rows[1][2] == "1234567.89"
    assert rows[2][1] == "Ọláyọ̀ paid ₦5,000.05 — ñ"


@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_the_limit_exactly_on_and_one_over(db, tenant_row, file_format) -> None:
    set_limit(db, tenant_row, 2)
    audits: list = []
    assert run(db, tenant_row, audits=audits, file_format=file_format).row_count == 2
    set_limit(db, tenant_row, 1)
    with pytest.raises(road.ExportTooLarge):
        run(db, tenant_row, audits=audits, file_format=file_format)
    ok, refused = audits
    assert (ok.refused, ok.row_count) == ("", 2)
    assert (refused.refused, refused.row_count, refused.file_format) == (
        "limit",
        2,
        file_format,
    )


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"perms": ("ticket.read",)}, "permission"),
        ({"perms": ("ticket.export",)}, "permission"),
        ({"file_format": "pdf"}, "format"),
        ({"delimiter": "#"}, "format"),
        ({"file_format": "xlsx", "bom": True}, "format"),
        ({"filters": {"search": "alice@example.test"}}, "filter"),
    ],
)
def test_every_refusal_is_audited_and_gives_no_file(db, tenant_row, kw, why) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused):
        run(db, tenant_row, audits=audits, **kw)
    (entry,) = audits
    assert (entry.refused, entry.row_count, entry.actor_id) == (why, 0, "alice")
    assert "alice@example.test" not in repr(entry)


@pytest.mark.parametrize("bad", [1.5, "x" * 40000])
def test_a_value_excel_cannot_hold_is_a_refusal(db, tenant_row, bad) -> None:
    audits: list = []
    rows = [{**ROWS[0], "subject": bad}]
    with pytest.raises(road.ExportRefused):
        run(db, tenant_row, rows=rows, audits=audits, file_format="xlsx")
    assert [a.refused for a in audits] == ["content"]


@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_a_failing_audit_means_no_file(
    db, tenant_row, file_format, monkeypatch
) -> None:
    def broken(db, tenant_id, entry):
        raise RuntimeError("no audit")

    monkeypatch.setattr(road, "record_export", broken)
    with pytest.raises(RuntimeError, match="no audit"):
        road.export_list(
            base._ctx(db, tenant_row),
            base._spec(reader=base.FakeReader(ROWS)),
            {},
            catalogue=CATALOGUE,
            columns=base._cols("number"),
            filters={},
            file_format=file_format,
        )


def test_no_caller_hands_in_the_audit_writer() -> None:
    import inspect

    for write in (
        road.export_list,
        road.export_workbook,
        road.export_csv_sections,
        road.export_fixed_file,
    ):
        assert "audit" not in inspect.signature(write).parameters


def test_the_gate_writes_the_audit_line_itself(db, tenant_row, monkeypatch) -> None:
    import uuid

    from dotmac_kernel.audit import AuditEvent
    from sqlalchemy import select

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    person = type("Person", (), {"id": uuid.uuid4()})()
    ctx = replace(
        base._ctx(db, tenant_row, actor=person),
        actor_id=str(person.id),
    )
    road.export_workbook(
        ctx,
        [table("s", 2)],
        code="invoice.book",
        read="ticket.read",
        permission="ticket.export",
        filename="x",
    )
    (event,) = db.scalars(
        select(AuditEvent).where(AuditEvent.tenant_id == tenant_row.id)
    ).all()
    assert (event.action, event.entity_id) == ("list.export", "invoice.book")
    assert event.actor_id == str(person.id)
    assert event.details["row_count"] == 2


# -- streams -------------------------------------------------------------------

COLUMNS = (SourceColumn("a"), SourceColumn("n", ColumnType.MONEY))


def breaking(count):
    for index in range(count):
        yield (f"row {index}", Decimal("1.00"))
    raise OSError("the database went away")


def drain(chunks):
    got = []
    try:
        for chunk in chunks:
            got.append(chunk)
    except Exception as exc:
        return b"".join(got), exc
    return b"".join(got), None


@pytest.mark.parametrize("count", [0, 3, 5000])
def test_a_broken_csv_stream_ends_with_the_incomplete_mark(count) -> None:
    from dotmac_kernel import tabular

    data, error = drain(tabular.csv_chunks(COLUMNS, breaking(count), row_limit=100_000))
    assert isinstance(error, OSError)
    lines = data.decode().splitlines()
    assert lines[-1] == tabular.INCOMPLETE_MARK
    assert len(lines) == count + 2


def test_a_stream_over_the_limit_is_marked_and_on_the_limit_is_not() -> None:
    from dotmac_kernel import tabular

    rows = [("a", 1), ("b", 2), ("c", 3)]
    data, error = drain(tabular.csv_chunks(COLUMNS, rows, row_limit=3))
    assert error is None and tabular.INCOMPLETE_MARK.encode() not in data
    data, error = drain(tabular.csv_chunks(COLUMNS, rows, row_limit=2))
    assert isinstance(error, tabular.TabularRefused)
    assert data.decode().splitlines() == ["a,n", "a,1", "b,2", tabular.INCOMPLETE_MARK]
    with pytest.raises(tabular.TabularRefused):
        list(tabular.csv_chunks(COLUMNS, rows, row_limit=3, incomplete_mark=" "))


def test_a_broken_excel_stream_does_not_open() -> None:
    import os

    from dotmac_kernel import tabular

    def noisy():
        for _ in range(3000):
            yield (os.urandom(64).hex(), 1)
        raise OSError("gone")

    for chunks in (
        tabular.xlsx_chunks(COLUMNS, noisy(), row_limit=100_000),
        tabular.xlsx_chunks(COLUMNS, noisy(), row_limit=2500),
    ):
        data, error = drain(chunks)
        assert error is not None and data
        with pytest.raises(zipfile.BadZipFile):
            zipfile.ZipFile(io.BytesIO(data))


def test_several_tables_in_one_csv() -> None:
    from dotmac_kernel import tabular

    sections = [
        tabular.CsvSection(
            (SourceColumn("k"), SourceColumn("v")),
            [("Customer", "=evil")],
            header=False,
            above=[("Statement",)],
        ),
        tabular.CsvSection(COLUMNS, [("x", Decimal("2.50"))]),
    ]
    data = b"".join(tabular.csv_sections(sections, row_limit=2))
    assert data.decode() == ("Statement\r\nCustomer,'=evil\r\n\r\na,n\r\nx,2.50\r\n")
    data, error = drain(tabular.csv_sections(sections, row_limit=1))
    assert error is not None
    assert data.decode().splitlines()[-1] == tabular.INCOMPLETE_MARK


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_a_large_stream_stays_within_a_memory_limit(kind) -> None:
    from dotmac_kernel import tabular

    write = tabular.csv_chunks if kind == "csv" else tabular.xlsx_chunks
    rows = ((f"row {i} " + "x" * 80, Decimal("10.25")) for i in range(150_000))
    tracemalloc.start()
    try:
        size = sum(len(c) for c in write(COLUMNS, rows, row_limit=150_000))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert size > 300_000  # every row was written (Excel is compressed)
    assert peak < 8_000_000, peak


def test_simultaneous_exports_do_not_mix(tenant_row, monkeypatch) -> None:
    monkeypatch.setattr(road, "export_limit", lambda db, tenant: 1000)
    results: dict = {}
    start = threading.Barrier(8)

    def one(n):
        rows = [
            {**ROWS[0], "id": str(i), "number": f"T{n}-{i}", "amount": Decimal(n)}
            for i in range(500)
        ]
        start.wait()
        audits: list = []
        out = run(
            db,
            tenant_row,
            rows=rows,
            audits=audits,
            file_format="xlsx" if n % 2 else "csv",
        )
        results[n] = (out, audits)

    # The reader, the limit and the savepoint are stand-ins here: one session is
    # never shared between requests, so no thread may touch this one.
    tenant_id = tenant_row.id
    assert tenant_id
    monkeypatch.setattr(road, "conflict_savepoint", lambda db: contextlib.nullcontext())
    db = types.SimpleNamespace()
    threads = [threading.Thread(target=one, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == list(range(8))
    for n, (out, audits) in results.items():
        if n % 2:
            numbers = [row[0][0] for row in sheet_rows(out.body)[1:]]
        else:
            numbers = [
                line.split(",")[0] for line in out.body.decode().splitlines()[1:]
            ]
        assert len(numbers) == 500
        assert all(value.startswith(f"T{n}-") for value in numbers)
        assert [a.row_count for a in audits] == [500]


# -- the fixed file ------------------------------------------------------------


def fixed(db, tenant, rows, audits, perms=("pay.export",), **kw):
    args = {
        "code": "payroll.bank",
        "read": "pay.export",
        "permission": "pay.export",
        "reason": "layout set by the bank",
        "filename": "PAY_2026-12.csv",
        "kinds": (ColumnType.TEXT, ColumnType.TEXT, ColumnType.MONEY),
    }
    args.update(kw)
    base.collect(audits)
    return road.export_fixed_file(base._ctx(db, tenant, perms=perms), rows, **args)


def test_a_fixed_file_is_written_as_given_and_audited_with_its_reason(
    db, tenant_row
) -> None:
    audits: list = []
    out = fixed(
        db,
        tenant_row,
        [["TIN", "Amount"], ['="0012"', Decimal("5000.50")], ["-A, B", None]],
        audits,
        kinds=(ColumnType.TEXT, ColumnType.MONEY),
    )
    assert out.body == b'TIN,Amount\r\n"=""0012""",5000.50\r\n"-A, B",\r\n'
    assert out.filename == "PAY_2026-12.csv"
    (entry,) = audits
    assert (entry.file_format, entry.row_count, entry.reason, entry.refused) == (
        "fixed",
        3,
        "layout set by the bank",
        "",
    )


@pytest.mark.parametrize(
    ("rows", "kw", "why"),
    [
        ([["a"]], {"perms": ("ticket.read",)}, "permission"),
        ([["a"]], {"reason": "  "}, "reason"),
        ([["a"]], {"delimiter": "~"}, "format"),
        ([[1.5]], {}, "content"),
        ([[True]], {}, "content"),
        ([["a\r\nb"]], {}, "content"),
        ([["a", None, None]] * 3, {}, "limit"),
    ],
)
def test_a_fixed_file_refusal_is_audited(db, tenant_row, rows, kw, why) -> None:
    set_limit(db, tenant_row, 2)
    audits: list = []
    with pytest.raises(road.ExportRefused):
        fixed(db, tenant_row, rows, audits, **kw)
    assert [a.refused for a in audits] == [why]


def test_a_fixed_file_on_the_limit_is_written(db, tenant_row) -> None:
    set_limit(db, tenant_row, 2)
    rows = [["a", None, None], ["b", None, None]]
    assert fixed(db, tenant_row, rows, []).row_count == 2


def test_the_normal_writer_has_no_switch_for_formula_protection() -> None:
    import inspect

    from dotmac_kernel import tabular

    for writer in (
        road.export_list,
        road.write_csv,
        tabular.csv_bytes,
        tabular.csv_sections,
        tabular.xlsx_bytes,
    ):
        names = set(inspect.signature(writer).parameters)
        assert not names & {"safe", "raw", "formulas", "protect", "reason"}


def _excel_text(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    return [cell.text or "" for cell in sheet.iter() if cell.tag.endswith("}t")]


def test_a_list_in_excel_comes_back_exactly_but_a_fixed_layout_has_no_mark() -> None:
    from dotmac_kernel import tabular

    texts = ["=1+1", "'@Ada", "+1,23", "\ufeff=1", "'t Hooft", "'5", "plain"]
    rows = [[text] for text in texts]
    sheet = tabular.Sheet((SourceColumn("h"),), rows, header=False)
    written = _excel_text(tabular.xlsx_bytes([sheet], row_limit=9))
    assert written != texts
    assert [road.original_cell(text) for text in written] == texts

    fixed_sheet = tabular.fixed_xlsx(
        [ColumnType.TEXT], rows, None, name="F", row_limit=9
    )
    assert _excel_text(fixed_sheet) == texts
    assert road.original_cell("'@Ada") == "@Ada"  # so never on a fixed layout


# -- prepared files ------------------------------------------------------------

RIGHTS = ("inv.read", "inv.export")


def table(name, count):
    from dotmac_kernel.tabular import Sheet

    return Sheet(
        (SourceColumn("item"), SourceColumn("amount", ColumnType.MONEY)),
        ((f"{name} {i}", Decimal("10.05")) for i in range(count)),
        name=name,
    )


def section(name, count, above=()):
    from dotmac_kernel.tabular import CsvSection

    sheet = table(name, count)
    return CsvSection(sheet.columns, sheet.rows, above=above)


def prepared(kind, db, tenant, counts, audits, perms=RIGHTS, **kw):
    args = {
        "code": "invoice.book",
        "read": "inv.read",
        "permission": "inv.export",
        "filename": "Invoices 2026-12",
    }
    args.update(kw)
    write, content = {
        "xlsx": (
            road.export_workbook,
            [table(f"s{n}", c) for n, c in enumerate(counts)],
        ),
        "csv": (
            road.export_csv_sections,
            [section(f"s{n}", c) for n, c in enumerate(counts)],
        ),
        "fixed": (
            road.export_fixed_file,
            ([f"line {i}"] for i in range(sum(counts))),
        ),
    }[kind]
    if kind == "fixed":
        args.setdefault("reason", "layout set by the bank")
        args.setdefault("kinds", (ColumnType.TEXT,))
    base.collect(audits)
    return write(base._ctx(db, tenant, perms=perms), content, **args)


KINDS = ["xlsx", "csv", "fixed"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_prepared_file_passes_the_gate_and_the_writer_counts(
    db, tenant_row, kind
) -> None:
    set_limit(db, tenant_row, 5)
    audits: list = []
    out = prepared(
        kind, db, tenant_row, (2, 3), audits, filters={"from_date": "2026-12-01"}
    )
    extension = "" if kind == "fixed" else f".{kind}"
    assert out.filename == f"Invoices 2026-12{extension}"
    assert out.row_count == 5  # counted while writing, from generators
    (entry,) = audits
    assert (entry.row_count, entry.refused, entry.actor_id) == (5, "", "alice")
    assert entry.filters == {"from_date": "2026-12-01"}
    with pytest.raises(road.ExportTooLarge):
        prepared(kind, db, tenant_row, (2, 4), audits)
    assert (audits[-1].refused, audits[-1].row_count) == ("limit", 6)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("perms", [(), ("inv.read",), ("inv.export",)])
def test_a_prepared_file_needs_both_rights(db, tenant_row, kind, perms) -> None:
    audits: list = []
    with pytest.raises(road.ExportForbidden):
        prepared(kind, db, tenant_row, (1,), audits, perms=perms)
    assert [a.refused for a in audits] == ["permission"]


def test_a_prepared_workbook_keeps_its_sheets_and_amounts(db, tenant_row) -> None:
    out = prepared("xlsx", db, tenant_row, (1, 2), [])
    with zipfile.ZipFile(io.BytesIO(out.body)) as book:
        assert "xl/worksheets/sheet2.xml" in book.namelist()
    assert sheet_rows(out.body)[1][1] == ("10.05", "number")


def test_lines_above_a_table_count_too(db, tenant_row) -> None:
    set_limit(db, tenant_row, 2)
    audits: list = []
    base.collect(audits)
    with pytest.raises(road.ExportTooLarge):
        road.export_csv_sections(
            base._ctx(db, tenant_row, perms=RIGHTS),
            [section("s", 1, above=[("a",), ("b",)])],
            code="invoice.book",
            read="inv.read",
            permission="inv.export",
            filename="x",
        )
    assert [a.refused for a in audits] == ["limit"]


@pytest.mark.parametrize("kind", ["xlsx", "csv"])
def test_a_source_that_breaks_gives_no_file(db, tenant_row, kind) -> None:
    write = road.export_workbook if kind == "xlsx" else road.export_csv_sections
    part = table("s", 0) if kind == "xlsx" else section("s", 0)
    audits: list = []
    base.collect(audits)
    with pytest.raises(road.ExportRefused):
        write(
            base._ctx(db, tenant_row, perms=RIGHTS),
            [replace(part, rows=breaking(3))],
            code="invoice.book",
            read="inv.read",
            permission="inv.export",
            filename="x",
        )
    assert [a.refused for a in audits] == ["content"]


@pytest.mark.parametrize(
    ("given", "name"),
    [
        ("../../etc/passwd", "passwd.csv"),
        ("C:\\tmp\\a.CSV", "a.CSV"),
        ('a"; b\r\n\x00\u202e.csv', "a__ b.csv"),
        ("..", "invoice.book.csv"),
        ("Ọlá ₦.csv", "_l_ _.csv"),
        ("x" * 400, "x" * 196 + ".csv"),
    ],
)
def test_a_file_name_is_cleaned(db, tenant_row, given, name) -> None:
    out = prepared("csv", db, tenant_row, (1,), [], filename=given)
    assert out.filename == name
    assert out.headers["Content-Disposition"] == f'attachment; filename="{name}"'


def test_a_list_export_takes_a_file_name(db, tenant_row) -> None:
    assert run(db, tenant_row, filename="../Payroll Dec").filename == (
        "Payroll Dec.csv"
    )


# -- values (third review) -----------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        "a\ufeffb",
        "a\x85b",
        "a\u2028b",
        "a\u2029b",
        "a\x9fb",
        "a\ud800b",
    ],
)
def test_a_fixed_file_refuses_what_is_not_a_value(db, tenant_row, bad) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused) as refused:
        fixed(db, tenant_row, [["a", "b", None], ["c", bad, None]], audits)
    assert str(refused.value).startswith("row 2, column 2: ")
    assert str(bad) not in str(refused.value)
    assert [a.refused for a in audits] == ["content"]


HIDDEN = [
    "\x00=1+1",
    "\x08=1+1",
    "\x1b@x",
    "\x7f=1+1",
    "\x9f+x",
    "\u00a0=1+1",
    "\u200b=1+1",
    "\u2060 \u3000=1+1",
    "\u2028=1+1",
    "\uff1d1+1",
    "\uff0bx",
    "\uff0dx",
    "\uff20x",
    "\ufe0f=1+1",
    "\U000e0100=1+1",
    "\u034f=1+1",
    "\u115f\u1160=1+1",
    "\u3164=1+1",
    "\uffa0=1+1",
    "\u2800=1+1",
]


@pytest.mark.parametrize("text", HIDDEN)
@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_a_hidden_formula_sign_is_seen(db, tenant_row, text, file_format) -> None:
    rows = [{**ROWS[0], "number": "n", "subject": text}]
    out = run(db, tenant_row, rows=rows, file_format=file_format)
    if file_format == "csv":
        cell = list(csv.reader(io.StringIO(out.body.decode())))[1][1]
    else:
        cell = sheet_rows(out.body)[1][1][0]
    kept = "".join(c for c in text if c not in "\x00\x08\x1b\x7f\x9f")
    assert cell == "'" + kept


def test_control_characters_are_removed_from_list_cells() -> None:
    data = road.write_csv(["a"], ["a"], [{"a": "x\x00y\x0bz\tq\nr"}])
    assert data == b'a\r\n"xyz\tq\nr"\r\n'


def test_one_dash_leaves_the_other_amounts_numbers(db, tenant_row) -> None:
    rows = [
        {
            "subject": None,
            "id": "1",
            "number": "a",
            "amount": Decimal("10.50"),
            "due": date(2026, 1, 2),
        },
        {"subject": None, "id": "2", "number": "b", "amount": "-", "due": "-"},
        {"subject": None, "id": "3", "number": "c", "amount": None, "due": None},
        {"subject": None, "id": "4", "number": "d", "amount": 7, "due": "unknown"},
    ]
    body = run(db, tenant_row, rows=rows, file_format="xlsx").body
    cells = [row[2:4] for row in sheet_rows(body)[1:]]
    assert [c[0] for c in cells] == [
        ("10.50", "number"),
        ("-", "text"),
        (None, "number"),  # a blank cell
        ("7", "number"),
    ]
    assert [c[1][1] for c in cells] == ["number", "text", "number", "text"]


@pytest.mark.parametrize("kind", [ColumnType.MONEY, ColumnType.INTEGER])
def test_text_in_a_number_column_stays_text(db, tenant_row, kind) -> None:
    from dotmac_kernel.tabular import Sheet

    values = ["0001234567", "007", "12", Decimal("12")]
    sheet = Sheet((SourceColumn("code", kind),), [[v] for v in values])
    base.collect([])
    out = road.export_workbook(
        base._ctx(db, tenant_row, perms=RIGHTS),
        [sheet],
        code="invoice.book",
        read="inv.read",
        permission="inv.export",
        filename="x",
    )
    assert [row[0] for row in sheet_rows(out.body)[1:]] == [
        ("0001234567", "text"),
        ("007", "text"),
        ("12", "text"),
        ("12", "number"),
    ]


@pytest.mark.parametrize(
    "bad", ["NaN", "sNaN", "-inf", "+Infinity", "INFINITY", " nan "]
)
@pytest.mark.parametrize("kind", [ColumnType.MONEY, ColumnType.DECIMAL])
def test_not_a_number_as_text_never_enters_an_amount_column(
    db, tenant_row, bad, kind
) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused, match="^row 2, column 2: "):
        fixed(
            db,
            tenant_row,
            [["Payee", "Amount"], ["a", bad]],
            audits,
            kinds=(ColumnType.TEXT, kind),
        )
    assert [a.refused for a in audits] == ["content"]


def test_a_payee_may_be_called_infinity_and_every_column_has_a_kind(
    db, tenant_row
) -> None:
    kinds = (ColumnType.TEXT, ColumnType.MONEY)
    out = fixed(db, tenant_row, [["Infinity", Decimal("1.00")]], [], kinds=kinds)
    assert out.body == b"Infinity,1.00\r\n"
    with pytest.raises(road.ExportRefused, match="^row 1, column 3: "):
        fixed(db, tenant_row, [["a", "1", "b"]], [], kinds=kinds)


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (99999999999, None),
        (123456789012, "0"),
        (123456789012345, "0"),
        (Decimal("99999999999.99"), "0.00"),
        (Decimal("-99999999999.99"), "0.00"),
        (Decimal("100000000000.00"), "0.00"),
        (Decimal("1234.50"), None),
    ],
)
def test_excel_shows_a_long_number_in_full(db, tenant_row, value, code) -> None:
    rows = [{**ROWS[0], "number": "n", "amount": value, "subject": None, "due": None}]
    body = run(db, tenant_row, rows=rows, file_format="xlsx").body
    with zipfile.ZipFile(io.BytesIO(body)) as book:
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
        styles = ElementTree.fromstring(book.read("xl/styles.xml"))  # noqa: S314
    cell = list(sheet.iter(f"{MAIN}row"))[1].findall(f"{MAIN}c")[2]
    assert cell.findtext(f"{MAIN}v") == str(value)
    xf = styles.find(f"{MAIN}cellXfs")[int(cell.get("s", "0"))]
    codes = {
        n.get("numFmtId"): n.get("formatCode") for n in styles.iter(f"{MAIN}numFmt")
    }
    assert codes.get(xf.get("numFmtId")) == code
    widths = {c.get("min"): float(c.get("width")) for c in sheet.iter(f"{MAIN}col")}
    assert widths["3"] >= len(str(value)) + 2


@pytest.mark.parametrize("kind", [None, "amount", "money"])
def test_an_unknown_kind_is_refused_before_the_first_row(db, tenant_row, kind) -> None:
    def rows():
        raise AssertionError("a row was read")
        yield

    audits: list = []
    with pytest.raises(road.ExportRefused, match="ColumnType"):
        fixed(db, tenant_row, rows(), audits, kinds=(ColumnType.TEXT, kind))
    assert [a.refused for a in audits] == ["format"]


def widths_of(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    return [float(c.get("width")) for c in sheet.iter(f"{MAIN}col")]


@pytest.mark.parametrize("writer", ["workbook", "stream"])
def test_every_excel_file_sizes_its_columns(db, tenant_row, writer) -> None:
    from dotmac_kernel.tabular import Sheet, xlsx_chunks

    columns = (
        SourceColumn("a", label="A heading much longer than its values"),
        SourceColumn("n", ColumnType.MONEY),
        SourceColumn("t"),
    )
    rows = [("x", Decimal("99999999999.99"), "y" * 500), ("x", 1, "z")]
    if writer == "stream":  # the road Reporting's files take
        data = b"".join(xlsx_chunks(columns, iter(rows), row_limit=2))
    else:
        base.collect([])
        data = road.export_workbook(
            base._ctx(db, tenant_row, perms=RIGHTS),
            [Sheet(columns, rows, formats={"n": "#,##0.00"})],
            code="invoice.book",
            read="inv.read",
            permission="inv.export",
            filename="x",
        ).body
    first, amount, text = widths_of(data)
    assert first == 39 and text == 60
    assert amount >= len("99,999,999,999.99") + 2


@pytest.mark.parametrize("end", ["done", "error", "gone"])
def test_the_file_set_aside_is_compressed_and_always_removed(monkeypatch, end) -> None:
    import random
    import tempfile

    from dotmac_kernel import tabular

    made: list = []
    sizes: list[int] = []

    class Watched(tempfile.SpooledTemporaryFile):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

        def __exit__(self, *exc) -> None:
            sizes.append(self.seek(0, 2))
            super().__exit__(*exc)

    monkeypatch.setattr(tabular.tempfile, "SpooledTemporaryFile", Watched)

    def rows():
        noise = random.Random(1)  # noqa: S311 - made-up text that packs badly
        for number in range(20_000):
            if end == "error" and number == 15_000:
                raise OSError("gone")
            yield (f"{number}", noise.randbytes(40).hex())

    columns = (SourceColumn("a"), SourceColumn("b"))
    chunks = tabular.xlsx_chunks(columns, rows(), row_limit=100_000)
    if end == "done":
        data = b"".join(chunks)
        with zipfile.ZipFile(io.BytesIO(data)) as book:
            part = book.read("xl/worksheets/sheet1.xml")
        assert part.count(b"<row>") == 20_001
        assert sizes[0] < len(part) / 1.5
    elif end == "error":
        with pytest.raises(OSError):
            list(chunks)
    else:
        next(chunks)
        next(chunks)  # the rows are being sent
        assert made and not made[0].closed
        chunks.close()
    assert made and all(f.closed for f in made)


# -- the one source of the limit ----------------------------------------------


@pytest.fixture
def own_limit(monkeypatch):
    """An app that answers the limit itself; undone afterwards."""
    monkeypatch.setattr(road, "_limit_source", road.settings_export_limit)
    return lambda source: road.install_export_limit(source)


def test_the_app_hands_the_gate_its_limit(db, tenant_row, own_limit) -> None:
    asked: list = []

    def mine(session, tenant_id):
        asked.append((session, tenant_id))
        return 1

    set_limit(db, tenant_row, 100)  # the app's answer wins: it is the one source
    own_limit(mine)
    audits: list = []
    with pytest.raises(road.ExportTooLarge) as refused:
        run(db, tenant_row, audits=audits)
    assert refused.value.limit == 1 and [a.refused for a in audits] == ["limit"]
    assert asked == [(db, tenant_row.id)]
    with pytest.raises(road.ExportTooLarge):
        prepared("xlsx", db, tenant_row, (2,), [])


@pytest.mark.parametrize("answer", [None, 0, -1, True, "5", 1_000_001, KeyError("x")])
@pytest.mark.parametrize("kind", ["list", "xlsx", "csv", "fixed"])
def test_no_known_limit_is_a_refusal_never_unlimited(
    db, tenant_row, own_limit, answer, kind
) -> None:
    def mine(session, tenant_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    own_limit(mine)
    audits: list = []
    with pytest.raises(road.ExportLimitUnknown):
        if kind == "list":
            run(db, tenant_row, audits=audits)
        else:
            prepared(kind, db, tenant_row, (1,), audits)
    assert [a.refused for a in audits] == ["limit"]


def test_there_is_one_source_only(own_limit) -> None:
    def mine(session, tenant_id):
        return 5

    own_limit(mine)
    own_limit(mine)  # composing twice is the same source
    with pytest.raises(ValueError, match="one source"):
        own_limit(lambda session, tenant_id: 6)


# -- the fixed Excel file ------------------------------------------------------

PAY_KINDS = (ColumnType.TEXT, ColumnType.MONEY, ColumnType.DATETIME)
PAY_FORMATS = ("@", "0.00;[Red]0.00", "dd/mm/yyyy;@")


def fixed_book(db, tenant, rows, audits, **kw):
    args = {
        "code": "payroll.bank",
        "read": "pay.export",
        "permission": "pay.export",
        "reason": "layout set by the bank",
        "filename": "PAY_2026-12",
        "kinds": PAY_KINDS,
        "formats": PAY_FORMATS,
    }
    args.update(kw)
    base.collect(audits)
    ctx = base._ctx(db, tenant, perms=("pay.export",))
    return road.export_fixed_workbook(ctx, rows, **args)


def read_cells(data):
    """(value, type, number format) of every cell of the first sheet."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
        styles = ElementTree.fromstring(book.read("xl/styles.xml"))  # noqa: S314
        names = book.read("xl/workbook.xml").decode()
    codes = {
        n.get("numFmtId"): n.get("formatCode") for n in styles.iter(f"{MAIN}numFmt")
    }
    rows = []
    for row in sheet.iter(f"{MAIN}row"):
        cells = []
        for cell in row.findall(f"{MAIN}c"):
            assert cell.find(f"{MAIN}f") is None
            xf = styles.find(f"{MAIN}cellXfs")[int(cell.get("s", "0"))]
            text = cell.findtext(f"{MAIN}is/{MAIN}t")
            kind = "text" if text is not None else "number"
            value = text if text is not None else cell.findtext(f"{MAIN}v")
            cells.append((value, kind, codes.get(xf.get("numFmtId"))))
        rows.append(cells)
    return rows, names


def test_a_fixed_workbook_is_written_as_given(db, tenant_row) -> None:
    audits: list = []
    out = fixed_book(
        db,
        tenant_row,
        [
            ["NAME", "AMOUNT", "DATE"],
            ["=Ade -x", Decimal("1234567.50"), date(2026, 12, 24)],
            ["0012", Decimal("0.00"), None],
        ],
        audits,
    )
    rows, names = read_cells(out.body)
    assert 'name="Sheet1"' in names
    assert rows == [
        [
            ("NAME", "text", "@"),
            ("AMOUNT", "text", PAY_FORMATS[1]),
            ("DATE", "text", PAY_FORMATS[2]),
        ],
        [
            ("=Ade -x", "text", "@"),  # no added apostrophe
            ("1234567.50", "number", PAY_FORMATS[1]),
            ("46380", "number", PAY_FORMATS[2]),
        ],
        [
            ("0012", "text", "@"),
            ("0.00", "number", PAY_FORMATS[1]),
            (None, "number", PAY_FORMATS[2]),  # empty, its format kept
        ],
    ]
    (entry,) = audits
    assert (entry.file_format, entry.row_count, entry.refused) == ("fixed", 3, "")
    assert entry.reason == "layout set by the bank"
    assert out.filename == "PAY_2026-12.xlsx"


@pytest.mark.parametrize(
    ("kind", "bad"),
    [
        (ColumnType.MONEY, 1.5),
        (ColumnType.MONEY, True),
        (ColumnType.MONEY, "NaN"),
        (ColumnType.MONEY, Decimal("Infinity")),
        (ColumnType.TEXT, "a\nb"),
        (ColumnType.MONEY, Decimal("1234567890123456.00")),
        (ColumnType.DATETIME, datetime(2026, 1, 1, tzinfo=UTC)),
        (ColumnType.DATETIME, date(1899, 1, 1)),
        (ColumnType.TEXT, date(2026, 1, 1)),
    ],
)
def test_a_fixed_workbook_refuses_what_it_cannot_write_exactly(
    db, tenant_row, kind, bad
) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused, match="^row 1, column 2: "):
        fixed_book(
            db,
            tenant_row,
            [["a", bad]],
            audits,
            kinds=(ColumnType.TEXT, kind),
            formats=None,
        )
    assert [a.refused for a in audits] == ["content"]


@pytest.mark.parametrize(
    "kw",
    [{"kinds": (None, "amount", ColumnType.TEXT)}, {"formats": ("@",)}],
)
def test_a_fixed_workbook_is_declared_before_its_first_row(db, tenant_row, kw) -> None:
    def rows():
        raise AssertionError("a row was read")
        yield

    audits: list = []
    with pytest.raises(road.ExportRefused):
        fixed_book(db, tenant_row, rows(), audits, **kw)
    assert [a.refused for a in audits] == ["format"]


def test_a_fixed_csv_has_the_bytes_of_the_plain_csv_writer(db, tenant_row) -> None:
    rows = [["Payee", "Account", "Amount"], ['A, "B"', "0012", Decimal("5000.05")]]
    plain = io.StringIO(newline="")
    csv.writer(plain).writerows(rows)
    out = fixed(db, tenant_row, rows, [])
    assert out.body == plain.getvalue().encode("utf-8")


# -- an import template: headings and one example, no data ---------------------


def test_a_template_is_headings_and_at_most_one_example(db) -> None:
    from dotmac_kernel.tabular import TemplateColumn, template_bytes

    columns = [
        TemplateColumn("Account", "0012"),
        TemplateColumn("=Note", "=1+1"),
        TemplateColumn("Amount", Decimal("5.00"), ColumnType.MONEY),
    ]
    assert template_bytes(columns) == (b"Account,'=Note,Amount\r\n0012,'=1+1,5.00\r\n")
    book = template_bytes(columns, file_format="xlsx")
    assert sheet_rows(book) == [
        [("Account", "text"), ("'=Note", "text"), ("Amount", "text")],
        [("0012", "text"), ("'=1+1", "text"), ("5.00", "number")],
    ]
    empty = [TemplateColumn("A"), TemplateColumn("B")]
    assert template_bytes(empty) == b"A,B\r\n"


def test_rows_cannot_be_passed_to_the_template_writer() -> None:
    import inspect

    from dotmac_kernel.tabular import TabularRefused, TemplateColumn, template_bytes

    assert list(inspect.signature(template_bytes).parameters) == [
        "columns",
        "file_format",
        "delimiter",
        "bom",
        "sheet_name",
    ]
    column = TemplateColumn("A")
    with pytest.raises(TypeError):
        template_bytes([column], [["data"]])
    for bad in (
        [["data", "more"]],
        [SourceColumn("a")],
        [TemplateColumn("A", ["row1", "row2"])],
        [TemplateColumn("A", iter(["row1"]))],
        [TemplateColumn("A", "x" * 201)],
        [TemplateColumn("", "x")],
        [TemplateColumn("A")] * 501,
        [],
    ):
        with pytest.raises(TabularRefused):
            template_bytes(bad)
    with pytest.raises(TabularRefused):
        template_bytes([column], file_format="pdf")


# -- a column the row does not have ---------------------------------------------


@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_a_row_without_a_declared_column_refuses_the_file(
    db, tenant_row, file_format
) -> None:
    audits: list = []
    short = {k: v for k, v in ROWS[1].items() if k != "amount"}
    with pytest.raises(road.ExportRefused, match="amount"):
        run(
            db,
            tenant_row,
            rows=[ROWS[0], short],
            audits=audits,
            file_format=file_format,
        )
    assert [(a.refused, a.row_count) for a in audits] == [("content", 2)]


def test_a_column_present_and_empty_is_written_blank(db, tenant_row) -> None:
    rows = [{**ROWS[0], "amount": None}]
    body = run(db, tenant_row, rows=rows).body.decode()
    assert list(csv.reader(io.StringIO(body)))[1][2] == ""


def test_the_csv_writer_refuses_a_missing_key() -> None:
    with pytest.raises(road.ExportRefused, match="'b'"):
        road.write_csv(["A", "B"], ["a", "b"], [{"a": "1"}])
    assert road.write_csv(["A"], ["a"], [{"a": None}]) == b'A\r\n""\r\n'


@pytest.mark.parametrize(
    "source",
    [{"state": "open"}, {"state_code": "open"}],
)
@pytest.mark.parametrize("file_format", ["csv", "xlsx"])
def test_a_status_column_may_come_from_any_of_its_keys(
    db, tenant_row, source, file_format
) -> None:
    out = road.export_list(
        base._ctx(db, tenant_row),
        base._spec(reader=base.FakeReader([{"id": "1", **source}])),
        {},
        catalogue=STATUS_CATALOGUE,
        columns=base._cols("state"),
        filters={},
        file_format=file_format,
    )
    assert out.row_count == 1
    text = out.body.decode() if file_format == "csv" else str(sheet_rows(out.body))
    assert "open" in text


def test_a_status_column_with_none_of_its_keys_refuses(db, tenant_row) -> None:
    with pytest.raises(road.ExportRefused, match="state"):
        road.export_list(
            base._ctx(db, tenant_row),
            base._spec(reader=base.FakeReader([{"id": "1", "number": "n"}])),
            {},
            catalogue=STATUS_CATALOGUE,
            columns=base._cols("state"),
            filters={},
        )


STATUS_CATALOGUE = ColumnCatalogueSpec(
    code="ticket.list",
    columns=(
        ColumnSpec(
            "state",
            base._t("t.state", "State"),
            required=True,
            kind="status",
            sortable=True,
        ),
    ),
    default_sort="state",
)


# -- a phone number is not a formula --------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["+234 801 234 5678", "+2348012345678", "+ 234 801", "+44 20 7946 0958"],
)
def test_a_phone_number_is_left_as_it_is(text) -> None:
    assert road.safe_cell(text) == text
    assert road.original_cell(road.safe_cell(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "+234-801",
        "+(234) 801",
        "+234 801x",
        "+234  801",  # two spaces
        "+234 801 ",  # does not end in a digit
        "+",
        "+ ",
        "+234\u00a0801",  # another kind of space
        "+234\u2009801",
        "+234\t801",
        "+234\n801",
        "+234\u200b801",  # hidden
        "\u200b+234 801",
        " +234 801",
        "'+234 801",
        "+\u0662\u0663\u0664",  # digits of another script
        "\uff0b234 801",
        "-234 801",
        "+234+801",
    ],
)
def test_anything_else_after_a_plus_stays_marked(text) -> None:
    assert road.safe_cell(text) == "'" + text
    assert road.original_cell(road.safe_cell(text)) == text


# -- an error of the app's own never reaches the person with a value --------------

PRIVATE = "Ada Obi 0123456789"
ERRORS = [ValueError, KeyError, RuntimeError, TypeError]


def _failing(error):
    yield ["a", Decimal("1.00")]
    raise error(PRIVATE)


def _refused_quietly(write, audits, caplog, error):
    """No file, one refused line, and the value is nowhere."""
    with pytest.raises(road.ExportRefused) as caught:
        write()
    said = caught.value
    assert PRIVATE not in str(said) and "Ada" not in repr(said)
    assert said.__cause__ is None and said.__context__ is None
    assert [a.refused for a in audits] == ["content"]
    assert "Ada" not in repr(audits)
    assert error.__name__ in caplog.text and "Ada" not in caplog.text


class _FailingReader(base.FakeReader):
    def __init__(self, error, where):
        super().__init__(ROWS)
        self.error, self.where = error, where

    def count(self, ctx, query):
        if self.where == "count":
            raise self.error(PRIVATE)
        return super().count(ctx, query)

    def rows(self, ctx, query, **kw):
        raise self.error(PRIVATE)


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("where", ["count", "rows"])
def test_a_list_reader_that_fails_is_a_quiet_refusal(
    db, tenant_row, caplog, error, where
) -> None:
    audits: list = []
    base.collect(audits)

    def write():
        road.export_list(
            base._ctx(db, tenant_row),
            base._spec(reader=_FailingReader(error, where)),
            {},
            catalogue=CATALOGUE,
            columns=base._cols("number"),
            filters={},
        )

    _refused_quietly(write, audits, caplog, error)


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("kind", ["xlsx", "csv", "fixed", "fixed_xlsx"])
def test_a_row_source_that_fails_is_a_quiet_refusal(
    db, tenant_row, caplog, error, kind
) -> None:
    from dotmac_kernel.tabular import CsvSection

    sheet = table("s", 0)
    content, write = {
        "xlsx": ([replace(sheet, rows=_failing(error))], road.export_workbook),
        "csv": (
            [CsvSection(sheet.columns, _failing(error))],
            road.export_csv_sections,
        ),
        "fixed": (_failing(error), road.export_fixed_file),
        "fixed_xlsx": (_failing(error), road.export_fixed_workbook),
    }[kind]
    kw = {}
    if kind.startswith("fixed"):
        kw = {"reason": "bank", "kinds": (ColumnType.TEXT, ColumnType.MONEY)}
    audits: list = []
    base.collect(audits)
    ctx = base._ctx(db, tenant_row, perms=RIGHTS)
    _refused_quietly(
        lambda: write(
            ctx,
            content,
            code="invoice.book",
            read="inv.read",
            permission="inv.export",
            filename="x",
            **kw,
        ),
        audits,
        caplog,
        error,
    )


def test_a_failed_statement_in_the_row_source_still_leaves_the_refused_line(
    db, tenant_row, monkeypatch
) -> None:
    from dotmac_kernel.audit import AuditEvent
    from sqlalchemy import select, text

    def rows():
        db.execute(text("SELECT * FROM no_such_table"))
        yield ["a", Decimal("1.00")]

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    person = type("Person", (), {"id": uuid.uuid4()})()
    with pytest.raises(road.ExportRefused):
        road.export_fixed_file(
            replace(
                base._ctx(db, tenant_row, actor=person, perms=RIGHTS),
                actor_id=str(person.id),
            ),
            rows(),
            code="invoice.book",
            read="inv.read",
            permission="inv.export",
            filename="x",
            reason="bank",
            kinds=(ColumnType.TEXT, ColumnType.MONEY),
        )
    (event,) = db.scalars(
        select(AuditEvent).where(AuditEvent.tenant_id == tenant_row.id)
    ).all()
    assert event.details["refused"] == "content"


# -- a fixed layout has every column ---------------------------------------------


@pytest.mark.parametrize("write", ["export_fixed_file", "export_fixed_workbook"])
@pytest.mark.parametrize("short", [[], ["b"], ["b", "c"]])
def test_a_fixed_line_that_is_too_short_is_refused(
    db, tenant_row, write, short
) -> None:
    audits: list = []
    base.collect(audits)
    with pytest.raises(road.ExportRefused, match="row 2: .* of 3 columns"):
        getattr(road, write)(
            base._ctx(db, tenant_row, perms=RIGHTS),
            [["a", "b", Decimal("1.00")], short],
            code="payroll.bank",
            read="inv.read",
            permission="inv.export",
            filename="x",
            reason="bank",
            kinds=(ColumnType.TEXT, ColumnType.TEXT, ColumnType.MONEY),
        )
    assert [(a.refused, a.row_count) for a in audits] == [("content", 2)]


# -- the widths of a fixed sheet -------------------------------------------------


def _fixed_sheet_xml(db, tenant, **kw) -> str:
    rows = [["0012", "a name long enough to be wider", Decimal("5.00")]]
    out = fixed_book(db, tenant, rows, [], **kw)
    with zipfile.ZipFile(io.BytesIO(out.body)) as book:
        return book.read("xl/worksheets/sheet1.xml").decode()


def _widths_in(xml: str) -> list[str]:
    root = ElementTree.fromstring(xml)  # noqa: S314 - this test wrote it
    return [c.get("width") for c in root.iter(f"{MAIN}col")]


def test_a_fixed_sheet_keeps_its_widths_unless_told(db, tenant_row) -> None:
    assert _widths_in(_fixed_sheet_xml(db, tenant_row)) == ["9", "32", "9"]


def test_a_fixed_sheet_can_state_no_width_at_all(db, tenant_row) -> None:
    plain = _fixed_sheet_xml(db, tenant_row)
    bare = _fixed_sheet_xml(db, tenant_row, column_widths=None)
    assert "<cols" not in bare and "<col " not in bare
    start, end = plain.index("<cols>"), plain.index("</cols>") + len("</cols>")
    assert bare == plain[:start] + plain[end:]  # nothing else differs


def test_a_fixed_sheet_takes_a_width_per_column(db, tenant_row) -> None:
    xml = _fixed_sheet_xml(db, tenant_row, column_widths=[12, 40.5, 15])
    assert _widths_in(xml) == ["12", "40.5", "15"]


@pytest.mark.parametrize(
    "widths",
    [
        [12, 40],
        [12, 40, 15, 9],
        [12, 40, 0],
        [12, 40, -1],
        [12, 40, 256],
        [12, 40, float("nan")],
        [12, 40, float("inf")],
        [12, 40, True],
        [12, 40, None],
        [12, 40, "9"],
        [],
        "abc",
    ],
)
def test_widths_that_do_not_fit_the_layout_are_refused(db, tenant_row, widths) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused):
        fixed_book(db, tenant_row, [["a", "b", None]], audits, column_widths=widths)
    assert [a.refused for a in audits] == ["format"]


# -- a line that is short on purpose ---------------------------------------------

WIDE = (ColumnType.TEXT,) * 26 + (ColumnType.MONEY,)
HEADINGS = [f"h{i}" for i in range(27)]
LINE = [f"c{i}" for i in range(26)] + [Decimal("5000.50")]


def _short_file(db, tenant, write, rows, audits=None, kinds=WIDE, **kw):
    base.collect(audits)
    return getattr(road, write)(
        base._ctx(db, tenant, perms=RIGHTS),
        rows,
        code="payroll.bank",
        read="inv.read",
        permission="inv.export",
        filename="x",
        reason="bank",
        kinds=kinds,
        **kw,
    )


def test_declared_short_lines_are_written_byte_for_byte(db, tenant_row) -> None:
    rows = [
        road.ShortLine(["BANK SCHEDULE, DECEMBER"]),
        HEADINGS,
        road.ShortLine(),
        LINE,
        road.ShortLine(["Total", Decimal("5000.50"), None]),
    ]
    audits: list = []
    out = _short_file(db, tenant_row, "export_fixed_file", rows, audits)
    assert out.body == (
        b'"BANK SCHEDULE, DECEMBER"\r\n'
        + ",".join(HEADINGS).encode()
        + b"\r\n\r\n"
        + ",".join(f"c{i}" for i in range(26)).encode()
        + b",5000.50\r\nTotal,5000.50,\r\n"
    )
    assert out.row_count == 5
    assert [(a.refused, a.row_count) for a in audits] == [("", 5)]


def test_declared_short_lines_leave_the_rest_of_a_sheet_empty(db, tenant_row) -> None:
    rows = [road.ShortLine(["Title"]), road.ShortLine(), ["a", "b", Decimal("1.00")]]
    full = [["Title", None, None], [None, None, None], ["a", "b", Decimal("1.00")]]
    kinds = (ColumnType.TEXT, ColumnType.TEXT, ColumnType.MONEY)

    def sheet(given):
        out = _short_file(db, tenant_row, "export_fixed_workbook", given, kinds=kinds)
        assert out.row_count == 3
        with zipfile.ZipFile(io.BytesIO(out.body)) as book:
            return book.read("xl/worksheets/sheet1.xml")

    assert sheet(rows) == sheet(full)


@pytest.mark.parametrize("write", ["export_fixed_file", "export_fixed_workbook"])
@pytest.mark.parametrize(
    "bad",
    [
        "short",
        "blank",
        "float",
        "line-end",
        "control",
        "declared-long",
        "long",
    ],
)
def test_what_a_fixed_line_still_refuses(db, tenant_row, write, bad) -> None:
    line = {
        "short": ["b"],
        "blank": [],
        "float": road.ShortLine([1.5]),
        "line-end": road.ShortLine(["a\r\nb"]),
        "control": road.ShortLine(["a\x00b"]),
        "declared-long": road.ShortLine(["a", "b", "c", "d"]),
        "long": ["a", "b", "c", "d"],
    }[bad]
    audits: list = []
    with pytest.raises(road.ExportRefused, match="row 2"):
        _short_file(
            db,
            tenant_row,
            write,
            [["a", "b", "c"], line],
            audits,
            kinds=(ColumnType.TEXT,) * 3,
        )
    assert [(a.refused, a.row_count) for a in audits] == [("content", 2)]


@pytest.mark.parametrize("write", ["export_fixed_file", "export_fixed_workbook"])
def test_a_short_line_counts_towards_the_limit(db, tenant_row, write) -> None:
    set_limit(db, tenant_row, 2)
    with pytest.raises(road.ExportTooLarge):
        _short_file(db, tenant_row, write, [road.ShortLine()] * 3)


def test_a_short_line_is_not_a_word_split_into_cells() -> None:
    with pytest.raises(TypeError):
        road.ShortLine("Title")


# -- a line break inside one named column ----------------------------------------

NOTE_KINDS = (ColumnType.TEXT, ColumnType.TEXT, ColumnType.TEXT)


def _noted(db, tenant, rows, audits=None, **kw):
    kw.setdefault("line_breaks", (2,))
    return _short_file(
        db, tenant, "export_fixed_file", rows, audits, kinds=NOTE_KINDS, **kw
    )


def test_a_named_column_keeps_its_line_breaks_byte_for_byte(db, tenant_row) -> None:
    rows = [
        road.ShortLine(["NCC RETURN"]),
        road.ShortLine(),
        ["1", "12 Marina\nLagos", "a"],
        road.ShortLine(),
        ["2", "Block A\r\nIkeja", "b"],
        road.ShortLine(),
        ["3", "plain", "c"],
    ]
    out = _noted(db, tenant_row, rows)
    assert out.body == (
        b"NCC RETURN\r\n\r\n"
        b'1,"12 Marina\nLagos",a\r\n\r\n'
        b'2,"Block A\r\nIkeja",b\r\n\r\n'
        b"3,plain,c\r\n"
    )
    read = list(csv.reader(io.StringIO(out.body.decode(), newline="")))
    assert read == [list(r.cells) if isinstance(r, road.ShortLine) else r for r in rows]
    assert out.row_count == 7


@pytest.mark.parametrize(
    "row",
    [
        ["a\nb", "x", "y"],  # a column not named
        ["1", "x", "a\nb"],
        ["1", "a\rb", "y"],  # a lone carriage return
        ["1", "a\n\rb", "y"],
        ["1", "a\n\x00", "y"],
        ["1", "a\n\tb", "y"],
        ["1", "a\u2028b", "y"],
        ["1", "a\x0bb", "y"],
    ],
)
def test_everything_else_stays_refused(db, tenant_row, row) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused, match="row 1, column"):
        _noted(db, tenant_row, [row], audits)
    assert [a.refused for a in audits] == ["content"]


def test_line_breaks_are_refused_unless_asked_for(db, tenant_row) -> None:
    with pytest.raises(road.ExportRefused, match="row 1, column 2"):
        _noted(db, tenant_row, [["1", "a\nb", "y"]], line_breaks=())


@pytest.mark.parametrize("named", [(0,), (4,), (True,), ("2",), 2, "2"])
def test_a_column_that_is_not_there_cannot_be_named(db, tenant_row, named) -> None:
    audits: list = []
    with pytest.raises(road.ExportRefused):
        _noted(db, tenant_row, [["1", "2", "3"]], audits, line_breaks=named)
    assert [a.refused for a in audits] == ["format"]


def test_a_workbook_has_no_such_option() -> None:
    import inspect

    assert "line_breaks" not in inspect.signature(road.export_fixed_workbook).parameters


# -- an empty cell keeps the format its column states ----------------------------

BANK = (ColumnType.TEXT, ColumnType.TEXT, ColumnType.MONEY)
BANK_FORMATS = ("@", "@", "#,##0.00")


def _bank_book(db, tenant, rows, **kw) -> bytes:
    kw.setdefault("formats", BANK_FORMATS)
    return _short_file(db, tenant, "export_fixed_workbook", rows, kinds=BANK, **kw).body


def _part(data: bytes, name: str = "xl/worksheets/sheet1.xml") -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return book.read(name).decode()


@pytest.mark.parametrize("empty", [None, ""])
def test_an_empty_cell_keeps_its_columns_format(db, tenant_row, empty) -> None:
    data = _bank_book(db, tenant_row, [["A Person", empty, empty]])
    (row,), _ = read_cells(data)
    assert row[1:] == [(None, "number", "@"), (None, "number", "#,##0.00")]


def test_a_column_without_a_format_gets_no_cell(db, tenant_row) -> None:
    data = _bank_book(db, tenant_row, [["a", None, None]], formats=("@", None, None))
    assert _part(data).split("</c>", 1)[1].startswith('<c r="B1"/><c r="C1"/></row>')


def test_what_a_short_line_leaves_out_stays_no_cell(db, tenant_row) -> None:
    data = _bank_book(
        db, tenant_row, [road.ShortLine(["Title"]), road.ShortLine(["T", None])]
    )
    first, second = _part(data).split("<row r=")[1:]
    assert first.split("</c>", 1)[1].startswith('<c r="B1"/><c r="C1"/></row>')
    stated = second.split("</c>", 1)[1]
    assert stated.startswith('<c r="B2" s="') and '/><c r="C2"/></row>' in stated


def test_a_sheet_without_formats_is_as_before(db, tenant_row) -> None:
    data = _bank_book(db, tenant_row, [["a", "", None], road.ShortLine()], formats=None)
    body = _part(data).split("<sheetData>", 1)[1].split("</sheetData>", 1)[0]
    assert body == (
        '<row r="1"><c r="A1" t="inlineStr">'
        '<is><t xml:space="preserve">a</t></is></c>'
        '<c r="B1"/><c r="C1"/></row>'
        '<row r="2"><c r="A2"/><c r="B2"/><c r="C2"/></row>'
    )


# -- a phone an earlier file marked ----------------------------------------------


@pytest.mark.parametrize("phone", ["+234 801 234 5678", "+44 20 7946 0958"])
def test_a_phone_marked_by_an_earlier_file_comes_back_without_the_mark(
    phone,
) -> None:
    # Written before phones stopped being marked, or by an app's own safe_cell.
    assert road.original_cell("'" + phone) == phone
    # Typed with an apostrophe, it is written with two and comes back exact.
    typed = "'" + phone
    assert road.safe_cell(typed) == "''" + phone
    assert road.original_cell(road.safe_cell(typed)) == typed
    assert road.original_cell("''" + phone) == "'" + phone
    assert road.original_cell(road.safe_cell(phone)) == phone


@pytest.mark.parametrize(
    "text",
    [
        "'Ada",
        "'234 801",
        "O'Neil",
        "'",
        "' ",
        # Never marked by Starter's writer: a plain number.
        "'+2348012345678",
        "'+2348031234567",
    ],
)
def test_an_ordinary_apostrophe_is_text(text) -> None:
    assert road.original_cell(text) == text


_AWKWARD = "'+ 01-=@a\u00a0\u200b\t\n\r\uff0b.,%\"|\u00e9"


def test_what_is_written_comes_back_whatever_it_was() -> None:
    """Every text of up to four awkward characters, and longer ones by hand.
    Control characters that ``safe_cell`` removes are the only exception."""
    import itertools

    texts = [
        "".join(parts)
        for size in range(5)
        for parts in itertools.product(_AWKWARD, repeat=size)
    ]
    phone = "+234 801 234 5678"
    texts += [
        mark + space + body
        for mark in ("", "'", "''", "'''")
        for space in ("", " ", "\u200b", "\t", " '")
        for body in (phone, "+2348012345678", "+234  801", "=1+1", "-5", "12,000", "-")
    ]
    wrong = [x for x in texts if road.original_cell(road.safe_cell(x)) != x]
    assert not wrong, wrong[:10]


def test_nothing_takes_the_mark_off_by_itself() -> None:
    """A file from elsewhere keeps its apostrophes: only a caller that knows the
    file is one of our exports calls ``original_cell``."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    callers = [
        path.relative_to(root).as_posix()
        for base_dir in ("app", "packages")
        for path in (root / base_dir).rglob("*.py")
        if path.name != "list_export.py"
        and "tests" not in path.parts
        and "original_cell" in path.read_text(encoding="utf-8")
    ]
    assert callers == []


# -- a fixed sheet says where each cell is ---------------------------------------


def _addresses(xml: str) -> list[tuple[str, list[str]]]:
    root = ElementTree.fromstring(xml)  # noqa: S314 - this test wrote it
    return [
        (row.get("r"), [cell.get("r") for cell in row.findall(f"{MAIN}c")])
        for row in root.iter(f"{MAIN}row")
    ]


def _letters_of(index: int) -> str:
    high, low = divmod(index, 26)
    return (chr(ord("A") + high - 1) if high else "") + chr(ord("A") + low)


def test_every_cell_of_a_fixed_sheet_carries_its_address(db, tenant_row) -> None:
    kinds = (ColumnType.TEXT,) * 27 + (ColumnType.MONEY,)
    full = [f"c{i}" for i in range(27)] + [Decimal("1.00")]
    gapped = ["a", None, "c"] + [None] * 24 + [Decimal("2.00")]
    out = _short_file(
        db,
        tenant_row,
        "export_fixed_workbook",
        [full, road.ShortLine(["Title"]), road.ShortLine(), gapped],
        kinds=kinds,
        formats=("@",) * 27 + ("0.00",),
    )
    expected = [
        (str(n), [f"{_letters_of(i)}{n}" for i in range(28)]) for n in range(1, 5)
    ]
    assert expected[0][1][25:] == ["Z1", "AA1", "AB1"]
    assert _addresses(_part(out.body)) == expected


def test_a_list_or_prepared_sheet_states_no_address(db, tenant_row) -> None:
    from dotmac_kernel.tabular import xlsx_bytes

    listed = run(db, tenant_row, file_format="xlsx").body
    prepared_sheet = xlsx_bytes([table("s", 2)], row_limit=9)
    for data in (listed, prepared_sheet):
        xml = _part(data)
        assert ' r="' not in xml.split("<sheetData>", 1)[1]


# -- who took the file -------------------------------------------------------


def _line(db, tenant_row):
    from dotmac_kernel.audit import AuditEvent
    from sqlalchemy import select

    (event,) = db.scalars(
        select(AuditEvent).where(AuditEvent.tenant_id == tenant_row.id)
    ).all()
    return event


def _take(ctx, read="ticket.read") -> None:
    road.export_workbook(
        ctx,
        [table("s", 1)],
        code="invoice.book",
        read=read,
        permission="ticket.export",
        filename="x",
    )


ACCOUNT, PARTY = uuid.uuid4(), uuid.uuid4()


def _with_account(ctx, actor_id):
    """``ctx`` whose person object has another id than the signed-in account."""
    return replace(ctx, actor=type("Actor", (), {"id": PARTY})(), actor_id=actor_id)


def test_the_line_names_the_account_never_the_person(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    _take(_with_account(base._ctx(db, tenant_row), str(ACCOUNT)))
    event = _line(db, tenant_row)
    assert (event.actor_type, event.actor_id) == ("user", str(ACCOUNT))
    assert event.actor_party_id is None


def test_a_refused_download_names_the_account_too(db, tenant_row, monkeypatch) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    ctx = base._ctx(db, tenant_row, perms=frozenset())
    with pytest.raises(road.ExportForbidden):
        _take(_with_account(ctx, str(ACCOUNT)))
    event = _line(db, tenant_row)
    assert (event.actor_id, event.actor_party_id) == (str(ACCOUNT), None)
    assert event.details["refused"] == "permission"


def test_without_a_signed_in_account_nothing_is_exported(
    db, tenant_row, monkeypatch
) -> None:
    from dotmac_kernel.audit import MissingAuditActorError

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    with pytest.raises(MissingAuditActorError):
        _take(_with_account(base._ctx(db, tenant_row), ""))


@pytest.mark.parametrize("off", [-1, 1])  # fewer rows than counted, and more
def test_a_list_that_gives_another_number_of_rows_than_it_counts_is_refused(
    db, tenant_row, monkeypatch, off
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    count = base.FakeReader.count
    monkeypatch.setattr(
        base.FakeReader,
        "count",
        lambda self, ctx, query: count(self, ctx, query) - off,
    )
    with pytest.raises(road.ExportChanged, match="try again"):
        base._export(db, tenant_row)
    event = _line(db, tenant_row)  # one line, and it is the refusal
    assert event.details["refused"] == "changed"


# -- a PDF the app renders ----------------------------------------------------

PDF = b"%PDF-1.7 made by the app"


def rendered(
    db,
    tenant,
    *,
    rows=3,
    most=10,
    perms=("ticket.read", "ticket.export"),
    body=PDF,
    printed=None,
    **kw,
):
    calls: list = []

    def render():
        calls.append(1)
        return body, rows if printed is None else printed

    out = road.export_rendered_file(
        base._ctx(db, tenant, perms=frozenset(perms)),
        kw.pop("render", render),
        code="report.ageing",
        read="ticket.read",
        permission="ticket.export",
        row_count=rows,
        max_rows=most,
        filename=kw.pop("filename", "../Ageing of\n dues"),
        csv_available=kw.pop("csv", True),
        **kw,
    )
    return out, calls


def test_a_rendered_pdf_is_released_with_its_line(db, tenant_row, monkeypatch) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)

    out, calls = rendered(db, tenant_row, rows=10, filters={"as_of": "2026-12-25"})

    assert out.body == PDF and calls == [1] and out.row_count == 10
    assert out.filename == "Ageing of dues.pdf"
    assert out.headers["Content-Type"] == "application/pdf"
    assert out.headers["Cache-Control"] == "no-store"
    assert out.headers["Content-Disposition"] == (
        'attachment; filename="Ageing of dues.pdf"'
    )
    details = _line(db, tenant_row).details
    assert (details["format"], details["row_count"]) == ("pdf", 10)
    assert details["filters"] == {"as_of": "2026-12-25"}
    assert "refused" not in details


@pytest.mark.parametrize("perms", [("ticket.read",), ("ticket.export",)])
def test_a_pdf_needs_both_rights_and_is_not_rendered_without(
    db, tenant_row, monkeypatch, perms
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)

    with pytest.raises(road.ExportForbidden):
        rendered(db, tenant_row, perms=perms, render=pytest.fail)

    assert _line(db, tenant_row).details["refused"] == "permission"


@pytest.mark.parametrize(
    "most, export_rows, csv_offered, has_csv, points_to_csv",
    [
        (10, 100, True, True, True),  # too long for a PDF only
        (10, 100, False, True, False),  # this list has no CSV
        (10, 10, True, True, False),  # the CSV would be refused too
        (100, 10, True, True, False),  # the export limit is the lower one
    ],
)
def test_a_long_pdf_is_refused_before_it_is_rendered(
    db, tenant_row, monkeypatch, most, export_rows, csv_offered, has_csv, points_to_csv
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    set_limit(db, tenant_row, export_rows)

    with pytest.raises(road.ExportPdfTooLarge) as refused:
        rendered(
            db, tenant_row, rows=11, most=most, csv=csv_offered, render=pytest.fail
        )

    assert (refused.value.count, refused.value.limit) == (11, 10)
    assert ("CSV" in str(refused.value)) is points_to_csv
    assert isinstance(refused.value, road.ExportTooLarge)
    details = _line(db, tenant_row).details
    assert (details["refused"], details["row_count"]) == ("limit", 11)


@pytest.mark.parametrize(
    "rows, most, why, error",
    [
        (None, 10, "content", road.ExportRefused),
        (-1, 10, "content", road.ExportRefused),
        (True, 10, "content", road.ExportRefused),
        (1, None, "limit", road.ExportLimitUnknown),
        (1, 0, "limit", road.ExportLimitUnknown),
    ],
)
def test_without_a_count_or_a_limit_there_is_no_pdf(
    db, tenant_row, monkeypatch, rows, most, why, error
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)

    with pytest.raises(error):
        rendered(db, tenant_row, rows=rows, most=most, render=pytest.fail)

    assert _line(db, tenant_row).details["refused"] == why


@pytest.mark.parametrize("printed", [2, 4, None, "3"])
def test_a_pdf_with_another_number_of_rows_is_not_handed_out(
    db, tenant_row, monkeypatch, printed
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)

    with pytest.raises(road.ExportChanged, match="try again"):
        rendered(db, tenant_row, render=lambda: (PDF, printed))

    details = _line(db, tenant_row).details
    assert (details["refused"], details["row_count"]) == ("changed", 3)


def test_a_pdf_with_the_counted_rows_is_handed_out(db, tenant_row) -> None:
    out, _ = rendered(db, tenant_row, rows=3, printed=3)

    assert out.row_count == 3


class Busy(Exception):
    pass


def _busy_after_a_statement(db):
    def render():
        from sqlalchemy import text

        db.execute(text("select 1"))
        raise Busy("account 0123456789 is busy")

    return render


def test_a_failed_render_is_recorded_without_its_words(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setattr(road, "record_export", REAL_RECORD)

    with pytest.raises(Busy, match="0123456789"):  # the app's own error goes on
        rendered(db, tenant_row, render=_busy_after_a_statement(db))

    event = _line(db, tenant_row)
    assert (event.details["refused"], event.details["row_count"]) == ("failed", 3)
    assert event.entity_id == "report.ageing" and event.actor_id
    assert "0123456789" not in repr(event.details)


def test_a_renderer_that_returns_the_pdf_alone_is_a_failure(db, tenant_row) -> None:
    audits: list = []
    base.collect(audits)

    with pytest.raises((TypeError, ValueError)):
        rendered(db, tenant_row, render=lambda: PDF)

    assert [a.refused for a in audits] == ["failed"]


@pytest.mark.parametrize("commits, lines", [(True, 1), (False, 0)])
def test_the_line_of_a_failed_render_lasts_only_if_the_caller_commits(
    db, tenant_row, monkeypatch, commits, lines
) -> None:
    from dotmac_kernel.audit import AuditEvent
    from sqlalchemy import func, select

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    tenant = tenant_row.id
    db.commit()  # the tenant was there before the request

    # A request as an app runs it: the error that gets out rolls back (ERP's
    # session dependency) or closes the session uncommitted (Sub's).
    with pytest.raises(Busy):
        try:
            rendered(db, tenant_row, render=_busy_after_a_statement(db))
        except Busy:
            if commits:
                db.commit()
            raise
    db.rollback()

    found = select(func.count()).select_from(AuditEvent)
    assert db.scalar(found.where(AuditEvent.tenant_id == tenant)) == lines


@pytest.mark.parametrize("body", [b"", b"<html>", None])
def test_what_is_not_a_pdf_is_not_released(db, tenant_row, body) -> None:
    audits: list = []
    base.collect(audits)

    with pytest.raises(road.ExportRefused):
        rendered(db, tenant_row, render=lambda: (body, 3))

    assert [a.refused for a in audits] == ["content"]


# -- a scheduled job as the one who exports --------------------------------------

JOB = "orders.weekly"


def _export_as(db, tenant, actor):
    return road.export_workbook(
        base._ctx(db, tenant, actor=actor),
        [table("s", 2)],
        code="invoice.book",
        read="ticket.read",
        permission="ticket.export",
        filename="x",
    )


def _events(db, tenant):
    from dotmac_kernel.audit import AuditEvent
    from sqlalchemy import select

    return db.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant.id)).all()


def _refused_job(db, tenant):
    from dotmac_kernel.audit import MissingAuditActorError

    with pytest.raises(MissingAuditActorError):
        _export_as(db, tenant, road.ExportJob(JOB))
    assert not _events(db, tenant)


def test_the_claimed_job_exports_in_its_own_name(db, tenant_row, monkeypatch) -> None:
    from dotmac_kernel.audit_record import claimed_run

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    with claimed_run("job", JOB):
        assert _export_as(db, tenant_row, road.ExportJob(JOB)).row_count == 2
    (event,) = _events(db, tenant_row)
    assert (event.actor_type, event.actor_id) == ("system", JOB)
    assert (event.actor_label, event.actor_party_id) == (f"job: {JOB}", None)


@pytest.mark.parametrize(
    "claimed", [None, ("job", "orders.other"), ("task", JOB), ("task", "a:b")]
)
def test_a_name_a_handler_gives_itself_is_not_the_job(
    db, tenant_row, monkeypatch, claimed
) -> None:
    """``job_actor`` can be opened by any code: only the runner's claim counts."""
    from contextlib import nullcontext

    from dotmac_kernel.audit_record import claimed_run, job_actor

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    with claimed_run(*claimed) if claimed else nullcontext(), job_actor(JOB):
        _refused_job(db, tenant_row)


def test_a_claim_is_not_replaced_from_inside() -> None:
    from dotmac_kernel.audit_record import claimed_job, claimed_run

    with claimed_run("task", "reporting:export"):
        with pytest.raises(RuntimeError), claimed_run("job", JOB):
            pass
        assert claimed_job() is None


def test_a_session_with_a_person_cannot_export_as_the_job(
    db, tenant_row, monkeypatch
) -> None:
    from dotmac_kernel.audit_record import claimed_run, set_audit_actor

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    set_audit_actor(db, actor_type="user", actor_id=str(uuid.uuid4()))
    with claimed_run("job", JOB):
        _refused_job(db, tenant_row)


def test_a_web_request_never_passes_as_a_job(db, tenant_row, monkeypatch) -> None:
    from dotmac_kernel.audit_record import claimed_run
    from dotmac_kernel.logging import request_id_var

    monkeypatch.setattr(road, "record_export", REAL_RECORD)
    token = request_id_var.set("r-1")
    try:
        with claimed_run("job", JOB):
            _refused_job(db, tenant_row)
    finally:
        request_id_var.reset(token)


@pytest.mark.parametrize("name", ["", " ", "x ", "a\nb", "n" * 121, None, 7])
def test_an_export_job_has_a_plain_name(name) -> None:
    with pytest.raises(ValueError):
        road.ExportJob(name)
