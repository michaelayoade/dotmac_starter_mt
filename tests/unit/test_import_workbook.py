"""Workbooks: what is read, and what is refused before or while reading."""

from __future__ import annotations

import csv
import io
import zipfile

import pytest
from dotmac_imports import workbook
from dotmac_imports.contracts import MalformedSource
from dotmac_imports.values import DAMAGED_CELL, FORMULA_CELL, NUMBER_CELL
from dotmac_imports.workbook import Workbook

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def text(value: str) -> str:
    return f'<c t="inlineStr"><is><t>{value}</t></is></c>'


def number(value: str, style: int = 0) -> str:
    return f'<c s="{style}"><v>{value}</v></c>'


def sheet(*rows: str) -> str:
    body = "".join(f'<row r="{n}">{cells}</row>' for n, cells in enumerate(rows, 1))
    return f'<worksheet xmlns="{MAIN}"><sheetData>{body}</sheetData></worksheet>'


def book(*sheets: str, extra: dict[str, str] | None = None) -> bytes:
    names = "".join(
        f'<sheet name="S{n}" sheetId="{n}" r:id="r{n}"/>'
        for n in range(1, len(sheets) + 1)
    )
    parts = {
        "[Content_Types].xml": "<Types/>",
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">'
        f"<sheets>{names}</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": "<Relationships>"
        + "".join(
            f'<Relationship Id="r{n}" Target="worksheets/sheet{n}.xml"/>'
            for n in range(1, len(sheets) + 1)
        )
        + "</Relationships>",
        "xl/styles.xml": f'<styleSheet xmlns="{MAIN}"><cellXfs>'
        '<xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        **{f"xl/worksheets/sheet{n}.xml": body for n, body in enumerate(sheets, 1)},
        **(extra or {}),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return out.getvalue()


def rows(data: bytes, **options: object) -> list[list[str]]:
    opened = Workbook(data)
    out = opened.to_csv(opened.sheet(), **options)
    return list(csv.reader(io.StringIO(out.decode(), newline="")))


def refused(data: bytes, match: str, **options: object) -> None:
    with pytest.raises(MalformedSource, match=match):
        rows(data, **options)


def test_cells_are_written_as_the_file_holds_them() -> None:
    head = text("Ref") + text("Amount") + text("Date")
    data = book(sheet(head, text("007") + number("1234.5") + number("46082", 1)))
    assert rows(data) == [["Ref", "Amount", "Date"], ["007", "1234.5", "2026-03-01"]]
    assert rows(data, decimal_sign="comma")[1][1] == "1234,5"


def test_row_numbers_stay_those_of_the_sheet() -> None:
    body = (
        f'<worksheet xmlns="{MAIN}"><sheetData>'
        f'<row r="3">{text("Ref")}</row><row r="6">{text("A")}</row>'
        "</sheetData></worksheet>"
    )
    assert rows(book(body), heading_row=3) == [[], [], ["Ref"], [], [], ["A"]]


def test_a_formula_a_number_code_and_a_cut_number_are_marked() -> None:
    head = text("Code") + text("Sum") + text("Long") + text("Err")
    line = (
        number("7")
        + "<c><f>A1+1</f><v>8</v></c>"
        + number("1234567890123456789")
        + '<c t="e"><v>#N/A</v></c>'
    )
    out = rows(book(sheet(head, line)), text_columns={"Code"})
    assert out[1] == [NUMBER_CELL, FORMULA_CELL, DAMAGED_CELL, "#N/A"]


def test_a_formula_heading_refuses_the_file() -> None:
    refused(book(sheet("<c><f>1</f></c>", text("a"))), "heading is a formula")


def test_several_sheets_are_never_guessed() -> None:
    data = book(sheet(text("a")), sheet(text("b")))
    refused(data, "several sheets")
    opened = Workbook(data)
    assert opened.headings(opened.sheet("S2")) == ("b",)
    assert rows(book(sheet(text("a")), sheet()))[0] == ["a"]


def test_password_and_old_files_say_so() -> None:
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64
    refused(ole + "EncryptedPackage".encode("utf-16-le"), "password")
    refused(ole, "old .xls")
    data = bytearray(book(sheet(text("a"))))
    at = data.index(b"PK\x01\x02")
    data[at + 8] |= 1  # the archive says its first part is encrypted
    refused(bytes(data), "password")


def test_not_a_workbook() -> None:
    refused(b"PK\x03\x04 nonsense", "not a readable workbook")


def test_a_document_type_is_refused() -> None:
    bomb = (
        '<!DOCTYPE worksheet [<!ENTITY a "aaaaaaaaaa">]>'
        f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{text("&a;")}</row>'
        "</sheetData></worksheet>"
    )
    refused(book(bomb), "document type")


def test_links_to_other_files_are_refused() -> None:
    part = "xl/externalLinks/externalLink1.xml"
    linked = book(sheet(text("a")), extra={part: "<a/>"})
    refused(linked, "other files")


@pytest.mark.parametrize(
    ("limit", "value", "match"),
    [
        ("MAX_FILE_BYTES", 100, "too large"),
        ("MAX_UNPACKED_BYTES", 100, "unpacks to too much"),
        ("MAX_PARTS", 2, "too many parts"),
        ("MAX_SHEETS", 1, "too many sheets"),
        ("MAX_COLUMNS", 1, "too many columns"),
        ("MAX_CELL_TEXT", 3, "too long"),
    ],
)
def test_every_limit_refuses(
    monkeypatch: pytest.MonkeyPatch, limit: str, value: int, match: str
) -> None:
    data = book(sheet(text("Name") + text("Code")), sheet())
    monkeypatch.setattr(workbook, limit, value)
    refused(data, match)


def test_more_rows_than_the_kind_takes_are_refused() -> None:
    data = book(sheet(text("a"), text("1"), text("2"), text("3")))
    refused(data, "more than 2 rows", max_rows=2)
    assert len(rows(data, max_rows=3)) == 4


def test_rows_out_of_order_or_past_the_last_are_refused() -> None:
    for numbers in ((2, 1), (1, 2_000_000)):
        body = "".join(f'<row r="{n}">{text("x")}</row>' for n in numbers)
        whole = f'<worksheet xmlns="{MAIN}"><sheetData>{body}</sheetData></worksheet>'
        refused(book(whole), "out of order")
