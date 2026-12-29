"""Reading an Excel workbook (.xlsx, .xlsm) into the CSV a run works on. The old
format (.xls) is read by `dotmac_imports.old_workbook`, to the same rules.

Standard library only, so a workbook is read by nothing that can run a macro,
fetch a link or calculate a formula. Everything is limited before and while it
is read: the parts of the archive, their unpacked size (counted, not believed),
sheets, columns and rows. A document type declaration, which an Office file
never has and entity bombs need, is refused.

What cannot be read for certain is written as a marker the row is refused for
(`dotmac_imports.values`): a formula, a spreadsheet error, a number cell in a
column that keeps what was typed, a number Excel has cut.
"""

from __future__ import annotations

import csv
import io
import re
import time
import zipfile
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import IO, Final
from xml.parsers import expat

from dotmac_imports.contracts import MalformedSource
from dotmac_imports.values import DAMAGED_CELL, FORMULA_CELL, NUMBER_CELL

MAX_FILE_BYTES: Final = 20 * 1024 * 1024
MAX_UNPACKED_BYTES: Final = 100 * 1024 * 1024
MAX_PARTS: Final = 2000
MAX_SHEETS: Final = 50
MAX_COLUMNS: Final = 200
MAX_CELL_TEXT: Final = 32_767
#: The last row a workbook can have.
MAX_SHEET_ROW: Final = 1_048_576
MAX_SHARED_STRINGS: Final = 500_000
#: The most a sheet may unpack into as CSV: what the file store takes back.
MAX_CSV_BYTES: Final = 20 * 1024 * 1024
#: Seconds one opened workbook may take to read.
MAX_SECONDS: Final = 30.0

#: Parts that hold programs: never read, and left out of the copy that is kept.
_MACRO_PARTS: Final = (
    "xl/vbaproject",
    "xl/vbadata",
    "xl/macrosheets/",
    "xl/dialogsheets/",
    "xl/activex/",
    "customui/",
)

_OLE: Final = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_STREAM: Final = "EncryptedPackage".encode("utf-16-le")
_CHUNK: Final = 65_536
_DATE_FORMATS: Final = frozenset(
    {14, 15, 16, 17, 22, *range(27, 37), *range(45, 48), *range(50, 59)}
)
_TIME_ONLY_FORMATS: Final = frozenset({18, 19, 20, 21, 45, 46, 47})
_CELL_REF: Final = re.compile(r"([A-Z]{1,3})(\d{1,7})")
_FORMAT_NOISE: Final = re.compile(r'"[^"]*"|\[[^\]]*\]|\\.|_.|\*.')

PASSWORD_MESSAGE: Final = (
    "the file is protected with a password; save it without one and upload again"
)
OLD_FORMAT_MESSAGE: Final = (
    "the old .xls format is not read; save the file as .xlsx or CSV"
)


@dataclass(frozen=True, slots=True)
class Sheet:
    name: str
    part: str


class _Stop(Exception):
    """Enough has been read."""


def is_workbook(data: bytes) -> bool:
    return data[:4] == b"PK\x03\x04" or data[:8] == _OLE


def open_workbook(data: bytes) -> Workbook:
    """The reader for the file's own format, whatever its name says."""
    if data[:8] == _OLE and _ENCRYPTED_STREAM not in data:
        from dotmac_imports.old_workbook import OldWorkbook

        return OldWorkbook(data)
    return Workbook(data)


def without_macros(data: bytes) -> bytes:
    """The bytes of an already opened .xlsx or .xlsm without its macro parts;
    a file that has none is returned as it is."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        kept = [
            info
            for info in archive.infolist()
            if not info.filename.lower().startswith(_MACRO_PARTS)
        ]
        if len(kept) == len(archive.infolist()):
            return data
        out = io.BytesIO()
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as copy:
                for info in kept:
                    copy.writestr(info.filename, archive.read(info))
        except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError):
            raise MalformedSource("the file is not a readable workbook") from None
    return out.getvalue()


class Workbook:
    """One uploaded workbook, checked on opening."""

    def __init__(self, data: bytes) -> None:
        if len(data) > MAX_FILE_BYTES:
            raise MalformedSource("the file is too large")
        if data[:8] == _OLE:
            if _ENCRYPTED_STREAM in data:
                raise MalformedSource(PASSWORD_MESSAGE)
            raise MalformedSource(OLD_FORMAT_MESSAGE)
        try:
            self._archive = zipfile.ZipFile(io.BytesIO(data))
            infos = self._archive.infolist()
        except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError):
            raise MalformedSource("the file is not a readable workbook") from None
        if len(infos) > MAX_PARTS:
            raise MalformedSource("the workbook has too many parts")
        if any(info.flag_bits & 0x1 for info in infos):
            raise MalformedSource(PASSWORD_MESSAGE)
        if sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
            raise MalformedSource("the workbook unpacks to too much")
        self._parts = {info.filename for info in infos}
        if len(self._parts) != len(infos):
            raise MalformedSource("the workbook names a part twice")
        if any(name.startswith("xl/externalLinks/") for name in self._parts):
            raise MalformedSource(
                "the workbook takes values from other files; paste them as values"
            )
        self._deadline = time.monotonic() + MAX_SECONDS
        self._unpacked = 0
        self._shared: list[str] | None = None
        self._styles: list[int] | None = None
        self._custom: dict[int, str] = {}
        self._date1904 = False
        self.sheets = self._read_sheets()

    # -- parts ------------------------------------------------------------

    def _parse(
        self,
        part: str,
        start: Callable[[str, dict[str, str]], None],
        end: Callable[[str], None] | None = None,
        text: Callable[[str], None] | None = None,
    ) -> None:
        def refuse(*_: object) -> None:
            raise MalformedSource("the workbook declares a document type")

        parser = expat.ParserCreate(namespace_separator="}")
        parser.StartDoctypeDeclHandler = refuse
        parser.StartElementHandler = lambda name, attrs: start(
            name.rpartition("}")[2], attrs
        )
        if end is not None:
            parser.EndElementHandler = lambda name: end(name.rpartition("}")[2])
        if text is not None:
            parser.CharacterDataHandler = text
        try:
            with self._open(part) as stream:
                while chunk := stream.read(_CHUNK):
                    self._unpacked += len(chunk)
                    if self._unpacked > MAX_UNPACKED_BYTES * 2:
                        raise MalformedSource("the workbook unpacks to too much")
                    self._time()
                    parser.Parse(chunk, False)
                parser.Parse(b"", True)
        except _Stop:
            return
        except MalformedSource:
            raise
        except Exception:
            # Whatever a damaged part raises; its text could quote a cell.
            raise MalformedSource("the workbook cannot be read") from None

    def _time(self) -> None:
        if time.monotonic() > self._deadline:
            raise MalformedSource("reading the workbook took too long")

    def _open(self, part: str) -> IO[bytes]:
        if part not in self._parts:
            raise MalformedSource("the workbook lacks a part it names")
        return self._archive.open(part)

    def _read_sheets(self) -> tuple[Sheet, ...]:
        targets: dict[str, str] = {}

        def relation(name: str, attrs: dict[str, str]) -> None:
            if name == "Relationship" and attrs.get("TargetMode") != "External":
                target = attrs.get("Target", "")
                target = target.lstrip("/") if target[:1] == "/" else f"xl/{target}"
                targets[attrs.get("Id", "")] = target

        self._parse("xl/_rels/workbook.xml.rels", relation)
        found: list[Sheet] = []

        def element(name: str, attrs: dict[str, str]) -> None:
            if name == "workbookPr":
                self._date1904 = attrs.get("date1904", "0") in ("1", "true")
            if name != "sheet" or attrs.get("state", "visible") != "visible":
                return
            relation_id = next(
                (value for key, value in attrs.items() if key.endswith("}id")), ""
            )
            part = targets.get(relation_id)
            if part and part.startswith("xl/worksheets/"):
                found.append(Sheet(attrs.get("name", "")[:120], part))
                if len(found) > MAX_SHEETS:
                    raise MalformedSource("the workbook has too many sheets")

        self._parse("xl/workbook.xml", element)
        return tuple(found)

    def _shared_strings(self) -> list[str]:
        if self._shared is not None:
            return self._shared
        strings: list[str] = []
        current: list[str] = []
        collecting = [False, False]  # in a text element, in a phonetic run

        def start(name: str, attrs: dict[str, str]) -> None:
            if name == "si":
                current.clear()
            elif name == "rPh":
                collecting[1] = True
            elif name == "t" and not collecting[1]:
                collecting[0] = True

        def end(name: str) -> None:
            if name == "t":
                collecting[0] = False
            elif name == "rPh":
                collecting[1] = False
            elif name == "si":
                strings.append("".join(current)[: MAX_CELL_TEXT + 1])
                if len(strings) > MAX_SHARED_STRINGS:
                    raise MalformedSource("the workbook holds too many texts")

        def text(value: str) -> None:
            if collecting[0]:
                current.append(value)

        if "xl/sharedStrings.xml" in self._parts:
            self._parse("xl/sharedStrings.xml", start, end, text)
        self._shared = strings
        return strings

    def _cell_formats(self) -> list[int]:
        if self._styles is not None:
            return self._styles
        styles: list[int] = []
        inside = [False]

        def start(name: str, attrs: dict[str, str]) -> None:
            if name == "numFmt":
                self._custom[int(attrs.get("numFmtId", "0"))] = attrs.get(
                    "formatCode", ""
                )
            elif name == "cellXfs":
                inside[0] = True
            elif name == "xf" and inside[0]:
                styles.append(int(attrs.get("numFmtId", "0")))

        def end(name: str) -> None:
            if name == "cellXfs":
                inside[0] = False

        if "xl/styles.xml" in self._parts:
            self._parse("xl/styles.xml", start, end)
        self._styles = styles
        return styles

    def _is_date(self, style: int) -> bool:
        formats = self._cell_formats()
        number = formats[style] if 0 <= style < len(formats) else 0
        if number in _DATE_FORMATS or number in _TIME_ONLY_FORMATS:
            return True
        code = self._custom.get(number)
        if code is None:
            return False
        bare = _FORMAT_NOISE.sub("", code.split(";")[0]).lower()
        return any(letter in bare for letter in "ymdhs") and "general" not in bare

    # -- rows -------------------------------------------------------------

    def rows(
        self, sheet: Sheet, *, limit: int | None = None
    ) -> list[tuple[int, dict[int, tuple[str, str]]]]:
        """The rows that hold something: row number, and each column's (type,
        text). Types: text, number, date, boolean, formula, error. Stops after
        `limit` such rows."""
        shared = self._shared_strings()
        self._cell_formats()
        rows: list[tuple[int, dict[int, tuple[str, str]]]] = []
        cells: dict[int, tuple[str, str]] = {}
        row = [0]
        cell: dict[str, str] = {}
        value: list[str] = []
        state = {"collect": False, "formula": False, "column": 0}

        def start(name: str, attrs: dict[str, str]) -> None:
            if name == "row":
                number = int(attrs.get("r", row[0] + 1))
                if not row[0] < number <= MAX_SHEET_ROW:
                    raise MalformedSource("the rows of the sheet are out of order")
                row[0] = number
                cells.clear()
                state["column"] = 0
            elif name == "c":
                cell.clear()
                cell.update(attrs)
                value.clear()
                state["formula"] = False
            elif name == "f":
                state["formula"] = True
            elif name in ("v", "t"):
                state["collect"] = True

        def text(data: str) -> None:
            if state["collect"]:
                value.append(data)

        def end(name: str) -> None:
            if name in ("v", "t"):
                state["collect"] = False
            elif name == "c":
                column = state["column"] + 1
                found = _CELL_REF.fullmatch(cell.get("r", ""))
                if found:
                    column = 0
                    for letter in found[1]:
                        column = column * 26 + ord(letter) - 64
                state["column"] = column
                read = self._cell(cell, "".join(value), bool(state["formula"]), shared)
                if read is None:
                    return
                if column > MAX_COLUMNS:
                    raise MalformedSource("the sheet has too many columns")
                cells[column] = read
            elif name == "row" and cells:
                rows.append((row[0], dict(cells)))
                if limit is not None and len(rows) >= limit:
                    raise _Stop

        self._parse(sheet.part, start, end, text)
        return rows

    def _cell(
        self, attrs: dict[str, str], value: str, formula: bool, shared: list[str]
    ) -> tuple[str, str] | None:
        if formula:
            return ("formula", "")
        kind = attrs.get("t", "n")
        if kind == "e":
            return ("error", value)
        if kind == "s":
            try:
                value = shared[int(value)]
            except (ValueError, IndexError):
                raise MalformedSource("the workbook cannot be read") from None
            kind = "str"
        if len(value) > MAX_CELL_TEXT:
            raise MalformedSource("a cell of the workbook is too long")
        if not value.strip():
            return None
        if kind in ("str", "inlineStr"):
            return ("text", value)
        if kind == "b":
            return ("boolean", "true" if value == "1" else "false")
        if kind == "d":
            return ("date", value.removesuffix("Z"))
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise MalformedSource("the workbook cannot be read") from None
        if not number.is_finite():
            raise MalformedSource("the workbook cannot be read")
        if self._is_date(int(attrs.get("s", "0") or 0)):
            return ("date", self._serial(number))
        # What Excel itself keeps: 15 significant digits.
        kept = Decimal(format(float(number), ".15g"))
        return ("number", format(kept, "f"))

    def _serial(self, number: Decimal) -> str:
        if not 0 < number < 2_958_466:
            return "#NUM!"
        if self._date1904:
            start = datetime(1904, 1, 1)
        elif number < 61:
            # Excel counts a 29 February 1900 that never was.
            return "#NUM!"
        else:
            start = datetime(1899, 12, 30)
        spreadsheet = start + timedelta(seconds=round(float(number) * 86400))
        if spreadsheet.hour or spreadsheet.minute or spreadsheet.second:
            return spreadsheet.isoformat()
        return spreadsheet.date().isoformat()

    # -- what a person chooses --------------------------------------------

    def sheets_with_data(self) -> tuple[Sheet, ...]:
        return tuple(sheet for sheet in self.sheets if self.rows(sheet, limit=1))

    def sheet(self, name: str | None = None) -> Sheet:
        """The named sheet, or the only one that holds something. Several and no
        name: refused, never the first by guess."""
        if name:
            for sheet in self.sheets:
                if sheet.name == name:
                    return sheet
            raise MalformedSource("the workbook has no sheet of that name")
        found = self.sheets_with_data()
        if not found:
            raise MalformedSource("the workbook holds no rows")
        if len(found) > 1:
            raise MalformedSource("the workbook has several sheets; choose one")
        return found[0]

    def headings(self, sheet: Sheet, heading_row: int = 1) -> tuple[str, ...]:
        for number, cells in self.rows(sheet, limit=heading_row):
            if number == heading_row:
                return _headings(cells)
        raise MalformedSource("there is no heading in the chosen row")

    def to_csv(
        self,
        sheet: Sheet,
        *,
        heading_row: int = 1,
        text_columns: Collection[str] = (),
        decimal_sign: str = "point",
        max_rows: int = 50_000,
    ) -> bytes:
        """The sheet as the CSV a run works on, with the same row numbers.

        `text_columns` are the headings of columns that keep what was typed: a
        number cell there is marked and its row refused.
        """
        rows = self.rows(sheet, limit=heading_row + max_rows + 1)
        if len(rows) > heading_row + max_rows:
            raise MalformedSource(f"the sheet has more than {max_rows} rows")
        heading = next((cells for number, cells in rows if number == heading_row), None)
        if heading is None:
            raise MalformedSource("there is no heading in the chosen row")
        names = _headings(heading)
        keeps = {index for index, name in enumerate(names, 1) if name in text_columns}
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        written = 0
        for number, cells in rows:
            while written < number - 1:
                writer.writerow(())
                written += 1
            written = number
            if number < heading_row:
                writer.writerow([])
                continue
            width = max(max(cells), len(names))
            line = []
            for column in range(1, width + 1):
                kind, text = cells.get(column, ("text", ""))
                if number == heading_row:
                    line.append(text.strip())
                    continue
                line.append(
                    _written(kind, text, column in keeps, decimal_sign=decimal_sign)
                )
            writer.writerow(line)
            # One long text used many times is small in the file and not here.
            if out.tell() > MAX_CSV_BYTES:
                raise MalformedSource("the sheet unpacks to too much")
        written_out = out.getvalue().encode("utf-8", "replace")
        if len(written_out) > MAX_CSV_BYTES:
            raise MalformedSource("the sheet unpacks to too much")
        return written_out


def _headings(cells: dict[int, tuple[str, str]]) -> tuple[str, ...]:
    if any(kind == "formula" for kind, _ in cells.values()):
        raise MalformedSource("a heading is a formula; type it as text")
    return tuple(
        cells.get(column, ("text", ""))[1].strip()
        for column in range(1, max(cells) + 1)
    )


def _written(kind: str, text: str, keeps: bool, *, decimal_sign: str) -> str:
    if kind == "formula":
        return FORMULA_CELL
    if kind == "error":
        return text or "#VALUE!"
    if kind == "number":
        if keeps:
            return NUMBER_CELL
        digits = text.lstrip("-").replace(".", "").strip("0")
        # A whole number of more than 15 digits was cut when Excel stored it.
        if len(text.lstrip("-").partition(".")[0]) > 15 or len(digits) > 15:
            return DAMAGED_CELL
        return text.replace(".", ",") if decimal_sign == "comma" else text
    return text


__all__ = [
    "MAX_COLUMNS",
    "MAX_CSV_BYTES",
    "MAX_FILE_BYTES",
    "MAX_SHEETS",
    "MAX_UNPACKED_BYTES",
    "MAX_SECONDS",
    "OLD_FORMAT_MESSAGE",
    "PASSWORD_MESSAGE",
    "Sheet",
    "Workbook",
    "is_workbook",
    "open_workbook",
    "without_macros",
]
