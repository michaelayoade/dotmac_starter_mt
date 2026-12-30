"""Old-format (.xls) workbooks and macro workbooks (.xlsm): the same limits and
the same strict reading as .xlsx. All data is made up."""

from __future__ import annotations

import csv
import io
import sys
import zipfile
from datetime import date

import pytest
import xlrd
import xlwt
from dotmac_imports import workbook
from dotmac_imports.contracts import MalformedSource
from dotmac_imports.values import FORMULA_CELL, NUMBER_CELL
from dotmac_imports.workbook import open_workbook, without_macros

from tests.unit.test_import_workbook import book, sheet, text


def xls(*sheets: list[list[object]], mode_1904: bool = False) -> bytes:
    made = xlwt.Workbook()
    made.dates_1904 = mode_1904
    dated = xlwt.easyxf(num_format_str="DD/MM/YYYY")
    for index, lines in enumerate(sheets, 1):
        page = made.add_sheet(f"S{index}")
        for r, line in enumerate(lines):
            for c, value in enumerate(line):
                if isinstance(value, date):
                    page.write(r, c, value, dated)
                elif value is not None:
                    page.write(r, c, value)
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def rows(data: bytes, **options: object) -> list[list[str]]:
    opened = open_workbook(data)
    out = opened.to_csv(opened.sheet(), **options)
    return list(csv.reader(io.StringIO(out.decode(), newline="")))


def refused(data: bytes, match: str, **options: object) -> None:
    with pytest.raises(MalformedSource, match=match):
        rows(data, **options)


def test_cells_are_read_as_from_a_new_workbook() -> None:
    data = xls(
        [
            ["Ref", "Amount", "Date", "Yes"],
            ["007", 1234.5, date(2026, 3, 1), True],
            [],
            ["B", 2, None, False],
        ]
    )
    assert rows(data) == [
        ["Ref", "Amount", "Date", "Yes"],
        ["007", "1234.5", "2026-03-01", "true"],
        [],
        ["B", "2", "", "false"],
    ]
    assert rows(data, decimal_sign="comma")[1][1] == "1234,5"


def test_dates_of_a_1904_workbook() -> None:
    data = xls([["Date"], [date(2026, 3, 1)]], mode_1904=True)
    assert rows(data)[1] == ["2026-03-01"]


def test_a_formula_a_number_code_and_an_error_are_never_read_as_values() -> None:
    made = xlwt.Workbook()
    page = made.add_sheet("S1")
    for column, name in enumerate(("Code", "Sum", "Err")):
        page.write(0, column, name)
    page.write(1, 0, 7)
    page.write(1, 1, xlwt.Formula("A2+1"))
    page.row(1).set_cell_error(2, "#DIV/0!")
    out = io.BytesIO()
    made.save(out)
    read = rows(out.getvalue(), text_columns={"Code"})
    assert read[1] == [NUMBER_CELL, FORMULA_CELL, "#DIV/0!"]


def test_a_formula_heading_refuses_the_file() -> None:
    refused(xls([[xlwt.Formula("1"), "a"]]), "heading is a formula")


def test_several_sheets_are_never_guessed() -> None:
    data = xls([["a"]], [["b"]])
    refused(data, "several sheets")
    opened = open_workbook(data)
    assert opened.headings(opened.sheet("S2")) == ("b",)


def test_without_the_reader_installed_the_file_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = xls([["a"]])
    monkeypatch.setitem(sys.modules, "xlrd", None)
    refused(data, "cannot be read here; save it as .xlsx")


def test_a_password_file_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(**_: object) -> None:
        raise xlrd.XLRDError("Workbook is encrypted")

    data = xls([["a"]])
    monkeypatch.setattr(xlrd, "open_workbook", locked)
    refused(data, "password")


def test_a_damaged_file_is_refused_without_its_content() -> None:
    data = xls([["Secretname"], ["Secretvalue"]])
    for broken in (data[:600], data[:512] + b"\xff" * 2048):
        with pytest.raises(MalformedSource) as caught:
            rows(broken)
        assert "Secret" not in str(caught.value)


@pytest.mark.parametrize(
    ("limit", "value", "match"),
    [
        ("MAX_FILE_BYTES", 100, "too large"),
        ("MAX_SHEETS", 1, "too many sheets"),
        ("MAX_COLUMNS", 1, "too many columns"),
        ("MAX_CELL_TEXT", 3, "too long"),
        ("MAX_SECONDS", -1.0, "took too long"),
    ],
)
def test_every_limit_refuses(
    monkeypatch: pytest.MonkeyPatch, limit: str, value: float, match: str
) -> None:
    data = xls([["Name", "Code"]], [["a"]])
    monkeypatch.setattr(workbook, limit, value)
    refused(data, match)


def test_the_time_limit_holds_for_new_workbooks_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workbook, "MAX_SECONDS", -1.0)
    refused(book(sheet(text("a"))), "took too long")


def test_more_rows_than_the_kind_takes_are_refused() -> None:
    data = xls([["a"], ["1"], ["2"], ["3"]])
    refused(data, "more than 2 rows", max_rows=2)
    assert len(rows(data, max_rows=3)) == 4


def test_macros_are_neither_run_nor_kept() -> None:
    macro = {
        "xl/vbaProject.bin": "MACRO",
        "xl/vbaData.xml": "<a>MACRO</a>",
        "xl/macrosheets/sheet1.xml": "<a>MACRO</a>",
        "xl/activeX/activeX1.bin": "MACRO",
    }
    data = book(sheet(text("Ref"), text("A")), extra=macro)
    kept = without_macros(data)
    names = zipfile.ZipFile(io.BytesIO(kept)).namelist()
    assert not set(macro) & set(names)
    assert rows(kept) == rows(data) == [["Ref"], ["A"]]
    assert without_macros(book(sheet(text("a")))) == book(sheet(text("a")))
