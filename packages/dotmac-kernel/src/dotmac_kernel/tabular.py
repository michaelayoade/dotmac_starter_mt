"""CSV and Excel output: the one writer, produced as a stream of byte chunks.

Both formats take the same description: typed columns (``SourceColumn``) and
rows of values in column order. A ``Sheet`` adds what only a file needs (name,
widths, number formats, frozen header); a caller that only wants bytes uses
``csv_bytes`` or ``xlsx_bytes`` and nothing that stores files.

Text goes through ``list_export.safe_cell`` in both: text a spreadsheet
could read as a formula gets a leading mark, and Excel text cells are inline
strings, never formulas. Control characters are dropped. Only a number value
becomes a numeric Excel cell (text stays text, leading zeros and all), and only
when Excel can hold all its digits, so nothing is rounded unseen. Above a row
limit the file is refused, never cut short. A CSV stream that stops early ends
with a visible line saying it is incomplete; an Excel stream that stops early
cannot be opened.
"""

from __future__ import annotations

import csv
import gzip
import io
import re
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Final
from xml.sax.saxutils import escape

from dotmac_kernel.datasets import ColumnType, SourceColumn
from dotmac_kernel.list_export import safe_cell

#: Excel's own limits: one cell, one sheet, a sheet's name.
MAX_CELL = 32767
MAX_SHEET_ROWS = 1_048_576
MAX_SHEET_COLUMNS = 16_384
MAX_SHEET_NAME = 31
#: A double keeps 15 significant digits.
_DIGITS = 15
#: From this many digits the General format no longer shows a number as it is.
_GENERAL_DIGITS = 12
#: (narrowest, widest) column, when a sheet states neither a width nor its own.
_WIDTHS = (9.0, 60.0)
#: The widest column Excel has.
_MAX_WIDTH = 255
#: The widest a heading makes a column; a longer one wraps.
_HEAD_WIDTH = 30
#: Row XML kept in memory before it goes to a temporary file.
_SPOOL = 1 << 20
_CONTROL = re.compile(r"[^\t\r\n\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
#: Excel reads ``_x003D_`` in a text as the character it numbers.
_EXCEL_ESCAPE = re.compile(r"_(?=x[0-9A-Fa-f]{4}_)")
_SHEET_NAME = re.compile(r"[\[\]:*?/\\\t\r\n]")
_COLOUR = re.compile(r"[0-9A-Fa-f]{6}")
_NUMBERS = frozenset({ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY})
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")
#: Excel's day zero; serials are only right from 1 March 1900.
_EPOCH = datetime(1899, 12, 30)
_FIRST_DATE = date(1900, 3, 1)
_DATE_FORMAT = "yyyy-mm-dd"
_MOMENT_FORMAT = "yyyy-mm-dd hh:mm:ss"
_TEXT_FORMAT = "@"
_RANGE = re.compile(r"([A-Z]{1,3})([0-9]+):([A-Z]{1,3})([0-9]+)")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_KINDS = frozenset({"", "list", "whole", "textLength", "custom"})
_CHUNK = 65536
#: The separators a delimited file may use.
SEPARATORS = (",", ";", "\t", "|")
#: The last line of a CSV stream that stopped before all its rows.
INCOMPLETE_MARK = "INCOMPLETE FILE: not all rows were written"
_BOM = b"\xef\xbb\xbf"


class TabularRefused(ValueError):
    """The file cannot be written as asked; what was produced is not a file."""


def check_separator(delimiter: str) -> str:
    if delimiter not in SEPARATORS:
        raise TabularRefused("a separator is a comma, semicolon, tab or bar")
    return delimiter


@dataclass(frozen=True, slots=True)
class Formula:
    """A formula written in code, never taken from data: a row value of this type
    is refused. ``{row}`` becomes the row number. No leading ``=``."""

    text: str

    def at(self, row: int) -> str:
        return self.text.replace("{row}", str(row))


@dataclass(frozen=True, slots=True)
class CellStyle:
    """Colours are six hex digits; ``border`` is the colour of a thin box."""

    fill: str | None = None
    colour: str | None = None
    border: str | None = None
    bold: bool = False
    wrap: bool = False
    horizontal: str | None = None
    vertical: str | None = None


@dataclass(frozen=True, slots=True)
class Check:
    """What Excel accepts in some columns, from ``rows[0]`` to ``rows[1]``.

    A ``list`` takes fixed ``choices`` or a ``formula`` naming a range. An empty
    ``kind`` only shows the prompt."""

    columns: Sequence[str]
    kind: str = "list"
    choices: Sequence[str] = ()
    formula: Formula | None = None
    second: Formula | None = None
    operator: str | None = None
    rows: tuple[int, int] = (2, MAX_SHEET_ROWS)
    allow_blank: bool = True
    error_title: str = ""
    error: str = ""
    prompt_title: str = ""
    prompt: str = ""


@dataclass(frozen=True, slots=True)
class Sheet:
    """One table of a file. ``widths`` and ``formats`` are keyed by column name."""

    columns: Sequence[SourceColumn]
    rows: Iterable[Sequence[object]]
    name: str = "Export"
    header: bool = True
    widths: Mapping[str, float] = field(default_factory=dict)
    #: (narrowest, widest) for the columns with no width of their own, which are
    #: sized to their longest value or heading; else from 9 to 60.
    fit_widths: tuple[float, float] | None = None
    #: A stated width gives way to a longer value, so none is cut or ``#####``.
    widen: bool = False
    #: The first rows that are headings or titles rather than data: they wrap,
    #: and none widens a column past ``_HEAD_WIDTH`` or past a stated width.
    head_rows: int = 0
    #: Excel number format codes, e.g. ``#,##0.00``, ``dd/mm/yyyy`` or ``@``.
    formats: Mapping[str, str] = field(default_factory=dict)
    header_style: CellStyle | None = None
    header_height: float | None = None
    row_height: float | None = None
    freeze_header: bool = False
    autofilter: bool = False
    hidden: bool = False
    #: The style of a data cell, by row index from 0 and column name.
    style: Callable[[int, str], CellStyle | None] | None = None
    #: Columns whose cells hold a formula; the row value is the shown result.
    formulas: Mapping[str, Formula] = field(default_factory=dict)
    checks: Sequence[Check] = ()
    #: Workbook names for ranges of this sheet, e.g. ``{"towns": "A2:A9"}``.
    names: Mapping[str, str] = field(default_factory=dict)


def cell_text(value: object) -> str:
    if isinstance(value, Enum) and isinstance(value.value, str):
        value = value.value
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, Decimal):
        text = format(value, "f")
    elif isinstance(value, datetime | date):
        text = value.isoformat()
    elif isinstance(value, str | int):
        text = str(value)
    else:
        raise TabularRefused(f"a {type(value).__name__} value cannot be exported")
    text = _CONTROL.sub("", text)
    if len(text) > MAX_CELL:
        raise TabularRefused(f"a cell is longer than {MAX_CELL} characters")
    return text


def _safe_text(value: object) -> str:
    return str(safe_cell(cell_text(value)))


def _label(column: SourceColumn) -> str:
    return _safe_text(column.label or column.name)


def _limited(
    rows: Iterable[Sequence[object]], limit: int
) -> Iterator[Sequence[object]]:
    for count, row in enumerate(rows, start=1):
        if count > limit:
            raise TabularRefused(f"the export has more than {limit} rows")
        yield row


@dataclass(frozen=True, slots=True)
class CsvSection:
    """One table of a CSV file, with its own columns. ``above`` are lines
    written before it (a title, a name and value), made safe like any cell."""

    columns: Sequence[SourceColumn]
    rows: Iterable[Sequence[object]]
    header: bool = True
    above: Sequence[Sequence[object]] = ()


def csv_sections(
    sections: Sequence[CsvSection],
    *,
    row_limit: int,
    delimiter: str = ",",
    bom: bool = False,
    incomplete_mark: str = INCOMPLETE_MARK,
) -> Iterator[bytes]:
    """Several tables in one CSV, an empty line between them, as byte chunks.

    ``row_limit`` counts data rows across all tables. If the stream cannot be
    finished (over the limit, a source that fails, a value that cannot be
    written) the last line is ``incomplete_mark`` and the error is raised."""
    check_separator(delimiter)
    if not incomplete_mark.strip():
        raise TabularRefused("the mark of an incomplete file cannot be empty")
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter)
    lead = _BOM if bom else b""

    def take() -> bytes:
        nonlocal lead
        data = lead + out.getvalue().encode("utf-8")
        lead = b""
        out.seek(0)
        out.truncate()
        return data

    used = 0
    try:
        for number, section in enumerate(sections):
            if number:
                writer.writerow([])
            for line in section.above:
                writer.writerow([_safe_text(value) for value in line])
            if section.header:
                writer.writerow([_label(column) for column in section.columns])
            for row in section.rows:
                used += 1
                if used > row_limit:
                    raise TabularRefused(f"the export has more than {row_limit} rows")
                writer.writerow(
                    [
                        _safe_text(value)
                        for _, value in zip(section.columns, row, strict=True)
                    ]
                )
                if out.tell() >= _CHUNK:
                    yield take()
    except Exception:
        writer.writerow([_safe_text(incomplete_mark)])
        yield take()
        raise
    if out.tell() or lead:
        yield take()


def csv_chunks(
    columns: Sequence[SourceColumn],
    rows: Iterable[Sequence[object]],
    *,
    row_limit: int,
    header: bool = True,
    delimiter: str = ",",
    bom: bool = False,
    incomplete_mark: str = INCOMPLETE_MARK,
) -> Iterator[bytes]:
    return csv_sections(
        [CsvSection(columns, rows, header)],
        row_limit=row_limit,
        delimiter=delimiter,
        bom=bom,
        incomplete_mark=incomplete_mark,
    )


def csv_bytes(
    sheet: Sheet, *, row_limit: int, delimiter: str = ",", bom: bool = False
) -> bytes:
    """One sheet as CSV; formats and widths do not apply."""
    return b"".join(
        csv_chunks(
            sheet.columns,
            sheet.rows,
            row_limit=row_limit,
            header=sheet.header,
            delimiter=delimiter,
            bom=bom,
        )
    )


class _Drain:
    """A write-only target ``zipfile`` can stream into; drained between rows."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.size = 0

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        self.size += len(data)
        return len(data)

    def flush(self) -> None:
        return None

    def take(self) -> bytes:
        data = b"".join(self.parts)
        self.parts, self.size = [], 0
        return data


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_DOCUMENT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def _attribute(text: str) -> str:
    return escape(_CONTROL.sub("", text), {'"': "&quot;"})


def _sheet_names(names: Sequence[str]) -> list[str]:
    """Each name made valid for Excel and unlike the others, ignoring case."""
    taken: set[str] = set()
    out: list[str] = []
    for raw in names:
        clean = _SHEET_NAME.sub("-", _CONTROL.sub("", raw))
        base = clean[:MAX_SHEET_NAME].strip(" '") or "Sheet"
        if base.casefold() == "history":  # reserved by Excel
            base += "_"
        name, number = base, 1
        while name.casefold() in taken:
            number += 1
            suffix = f" ({number})"
            name = base[: MAX_SHEET_NAME - len(suffix)] + suffix
        taken.add(name.casefold())
        out.append(name)
    return out


def _defined(sheets: Sequence[Sheet], names: Sequence[str]) -> str:
    out: list[str] = []
    taken: set[str] = set()
    for sheet, title in zip(sheets, names, strict=True):
        quoted = title.replace("'", "''")
        for name, cells in sheet.names.items():
            found = _RANGE.fullmatch(cells)
            if not _NAME.fullmatch(name) or not found or name.casefold() in taken:
                raise TabularRefused(f"not a usable range name: {name!r} {cells!r}")
            taken.add(name.casefold())
            a, b, c, d = found.groups()
            target = escape(f"'{quoted}'!${a}${b}:${c}${d}")
            out.append(f'<definedName name="{name}">{target}</definedName>')
    return f"<definedNames>{''.join(out)}</definedNames>" if out else ""


def _package(source: Sequence[Sheet]) -> dict[str, str]:
    names = _sheet_names([sheet.name for sheet in source])
    shown = [n for n, sheet in enumerate(source) if not sheet.hidden]
    if not shown:
        raise TabularRefused("a workbook needs a sheet that is not hidden")
    view = (
        f'<bookViews><workbookView firstSheet="{shown[0]}" '
        f'activeTab="{shown[0]}"/></bookViews>'
        if shown[0]
        else ""
    )
    numbers = range(1, len(names) + 1)
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{n}.xml" '
        f'ContentType="{_TYPE}.worksheet+xml"/>'
        for n in numbers
    )
    sheets = "".join(
        f'<sheet name="{_attribute(name)}" sheetId="{n}" '
        + ('state="hidden" ' if sheet.hidden else "")
        + f'r:id="rId{n}"/>'
        for n, name, sheet in zip(numbers, names, source, strict=True)
    )
    links = "".join(
        f'<Relationship Id="rId{n}" Type="{_DOCUMENT}/worksheet" '
        f'Target="worksheets/sheet{n}.xml"/>'
        for n in numbers
    )
    return {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType='
            '"application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" '
            f'ContentType="{_TYPE}.sheet.main+xml"/>'
            f'<Override PartName="/xl/styles.xml" ContentType="{_TYPE}.styles+xml"/>'
            f"{overrides}</Types>"
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{_RELS}"><Relationship Id="rId1" '
            f'Type="{_DOCUMENT}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_DOCUMENT}">'
            f"{view}<sheets>{sheets}</sheets>{_defined(source, names)}</workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{_RELS}">{links}'
            f'<Relationship Id="rId{len(names) + 1}" Type="{_DOCUMENT}/styles" '
            'Target="styles.xml"/></Relationships>'
        ),
    }


class _Styles:
    """The cell formats a workbook uses; index 0 is the plain cell."""

    def __init__(self) -> None:
        self._used: dict[tuple[str | None, CellStyle | None], int] = {(None, None): 0}

    def index(self, number: str | None = None, style: CellStyle | None = None) -> int:
        return self._used.setdefault((number, style), len(self._used))

    def xml(self) -> str:
        font = '<sz val="11"/><name val="Calibri"/>'
        fonts = [f"<font>{font}</font>"]
        fills = [
            '<fill><patternFill patternType="none"/></fill>',
            '<fill><patternFill patternType="gray125"/></fill>',
        ]
        borders = ["<border/>"]
        formats: list[str] = []
        cells: list[str] = []
        for number, style in self._used:
            style = style or CellStyle()
            number_id = font_id = fill_id = border_id = 0
            if number is not None:
                number_id = 164 + len(formats)
                formats.append(
                    f'<numFmt numFmtId="{number_id}" '
                    f'formatCode="{_attribute(number)}"/>'
                )
            if style.bold or style.colour:
                font_id = len(fonts)
                mark = "<b/>" if style.bold else ""
                tint = f'<color rgb="FF{_hex(style.colour)}"/>' if style.colour else ""
                fonts.append(f"<font>{mark}{tint}{font}</font>")
            if style.fill:
                fill_id = len(fills)
                fills.append(
                    '<fill><patternFill patternType="solid">'
                    f'<fgColor rgb="FF{_hex(style.fill)}"/></patternFill></fill>'
                )
            if style.border:
                border_id = len(borders)
                tint = f'<color rgb="FF{_hex(style.border)}"/>'
                sides = "".join(
                    f'<{side} style="thin">{tint}</{side}>'
                    for side in ("left", "right", "top", "bottom")
                )
                borders.append(f"<border>{sides}</border>")
            align = "".join(
                f' {key}="{_attribute(value)}"'
                for key, value in (
                    ("horizontal", style.horizontal),
                    ("vertical", style.vertical),
                    ("wrapText", "1" if style.wrap else None),
                )
                if value
            )
            cells.append(
                f'<xf numFmtId="{number_id}" fontId="{font_id}" fillId="{fill_id}" '
                f'borderId="{border_id}" xfId="0" applyNumberFormat="1" '
                'applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
                + (f"<alignment{align}/>" if align else "")
                + "</xf>"
            )

        def block(tag: str, items: list[str]) -> str:
            return f'<{tag} count="{len(items)}">{"".join(items)}</{tag}>'

        return (
            f'{_HEAD}<styleSheet xmlns="{_MAIN}">'
            + (block("numFmts", formats) if formats else "")
            + block("fonts", fonts)
            + block("fills", fills)
            + block("borders", borders)
            + block(
                "cellStyleXfs",
                ['<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'],
            )
            + block("cellXfs", cells)
            + block(
                "cellStyles",
                ['<cellStyle name="Normal" xfId="0" builtinId="0"/>'],
            )
            + "</styleSheet>"
        )


def _hex(colour: str) -> str:
    if not _COLOUR.fullmatch(colour):
        raise TabularRefused("a colour is six hex digits")
    return colour


def _styled(style: int) -> str:
    return f' s="{style}"' if style else ""


def _literal(text: str) -> str:
    """``text`` as XML that Excel shows as it is."""
    return escape(_EXCEL_ESCAPE.sub("_x005F_", text))


def _text_cell(text: str, style: int = 0) -> str:
    return (
        f'<c{_styled(style)} t="inlineStr"><is>'
        f'<t xml:space="preserve">{_literal(text)}</t></is></c>'
    )


def _fits_excel(text: str) -> bool:
    if not _NUMBER.fullmatch(text) or len(text) > 2 * _DIGITS + 2:
        return False
    return len(text.lstrip("-").replace(".", "").strip("0")) <= _DIGITS


def _real(value: object) -> bool:
    """A number as a value; text that reads like one (an account number) is not."""
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _long_format(text: str) -> str | None:
    """Excel's General format shows 12 digits or more as ``1.23E+12``: the format
    that shows them all, or ``None`` for a shorter number."""
    whole, _, part = text.lstrip("-").partition(".")
    if len(whole.lstrip("0")) + len(part.rstrip("0")) < _GENERAL_DIGITS:
        return None
    places = len(part) if len(part) <= 4 else len(part.rstrip("0"))
    return f"0.{'0' * places}" if places else "0"


def _shown_length(value: object, number: str | None) -> int:
    """The characters Excel needs to show a value under ``number``."""
    text = cell_text(value)
    if _real(value) and number != _TEXT_FORMAT and _fits_excel(text):
        if number is None and _long_format(text) is None:
            return len(text)
        # A format may group the thousands and add decimals and a sign.
        places = max(len(text.partition(".")[2]), 2 if number else 0)
        grouped = len(format(Decimal(text), f",.{places}f"))
        return grouped + (2 if number else 0)
    if isinstance(value, date):
        return max(len(text), len(number or ""))
    return max(len(line) for line in text.split("\n"))


def _serial(value: date) -> str | None:
    """The Excel day number, or ``None`` when Excel cannot hold the value: a
    moment with a time zone (it would be lost) or a date before March 1900."""
    if isinstance(value, datetime):
        if value.tzinfo is not None or value.date() < _FIRST_DATE:
            return None
        return repr((value - _EPOCH) / timedelta(days=1))
    if value < _FIRST_DATE:
        return None
    return str((value - _EPOCH.date()).days)


class _NoCell(str):
    """What a fixed sheet's short line leaves out: no cell, whatever its column."""


NO_CELL: Final = _NoCell()


def _cell(
    column: SourceColumn,
    value: object,
    number: str | None,
    styles: _Styles,
    style: CellStyle | None,
    formula: str | None,
    as_given: bool = False,
) -> str:
    text = cell_text(value)
    if formula is None:
        if not text:
            # A fixed layout keeps the format its column states on an empty cell.
            if as_given and number and value is not NO_CELL:
                return f"<c{_styled(styles.index(number, style))}/>"
            return "<c/>"  # truly blank, so a list check sees no value
        if number != _TEXT_FORMAT:
            if column.type in _NUMBERS and _real(value) and _fits_excel(text):
                number = number or _long_format(text)
                index = styles.index(number, style) if number or style else 0
                return f"<c{_styled(index)}><v>{text}</v></c>"
            if column.type is not ColumnType.TEXT and isinstance(value, date):
                serial = _serial(value)
                if serial is not None:
                    default = (
                        _MOMENT_FORMAT if isinstance(value, datetime) else _DATE_FORMAT
                    )
                    moments = (ColumnType.DATETIME, ColumnType.DATE)
                    own = number if column.type in moments else None
                    index = styles.index(own or default, style)
                    return f"<c{_styled(index)}><v>{serial}</v></c>"
    index = styles.index(number, style) if number or style else 0
    if formula is None:
        return _text_cell(text if as_given else str(safe_cell(text)), index)
    head = f"<f>{escape(formula)}</f>"
    if _real(value) and _fits_excel(text):
        return f"<c{_styled(index)}>{head}<v>{text}</v></c>"
    shown = _literal(str(safe_cell(text)))
    return f'<c{_styled(index)} t="str">{head}<v>{shown}</v></c>'


def _letters(count: int) -> str:
    out = ""
    while count:
        count, rest = divmod(count - 1, 26)
        out = chr(ord("A") + rest) + out
    return out


def _checked(sheet: Sheet) -> None:
    if not 0 < len(sheet.columns) <= MAX_SHEET_COLUMNS:
        raise TabularRefused("a sheet needs between 1 and 16384 columns")
    names = {column.name for column in sheet.columns}
    used = {*sheet.widths, *sheet.formats, *sheet.formulas}
    used.update(name for check in sheet.checks for name in check.columns)
    if used - names:
        raise TabularRefused(f"no such column(s): {sorted(used - names)}")


def _check_xml(sheet: Sheet, check: Check) -> str:
    first, last = check.rows
    order = [column.name for column in sheet.columns]
    letters = [_letters(order.index(name) + 1) for name in check.columns]
    values = [check.formula, check.second]
    formulas = [value.at(first) if value else None for value in values]
    if check.choices:
        barred = set(',"\t\r\n')
        if any(_CONTROL.search(c) or barred & set(c) for c in check.choices):
            raise TabularRefused(
                "a fixed choice has no comma, quote mark or control character"
            )
        fixed = ",".join(str(safe_cell(c)) for c in check.choices)
        if len(fixed) > 255:
            raise TabularRefused("fixed choices are longer than Excel allows")
        formulas[0] = f'"{fixed}"'
    if check.kind not in _KINDS or not letters or not 1 <= first <= last:
        raise TabularRefused(f"not a usable check: {check.kind!r}")
    attributes = [
        ("type", check.kind),
        ("allowBlank", "1" if check.allow_blank else ""),
        ("showErrorMessage", "1" if check.error_title or check.error else ""),
        ("errorTitle", check.error_title),
        ("error", check.error),
        ("showInputMessage", "1" if check.prompt_title or check.prompt else ""),
        ("promptTitle", check.prompt_title),
        ("prompt", check.prompt),
        ("operator", check.operator or ""),
        ("sqref", " ".join(f"{a}{first}:{a}{last}" for a in letters)),
    ]
    head = "".join(f' {k}="{_attribute(v)}"' for k, v in attributes if v)
    body = "".join(
        f"<formula{n}>{escape(text)}</formula{n}>"
        for n, text in enumerate(formulas, start=1)
        if text is not None
    )
    return f"<dataValidation{head}>{body}</dataValidation>"


def _columns_xml(
    sheet: Sheet, longest: Sequence[int], headed: Sequence[int] = ()
) -> str:
    """Every column wide enough for its longest value, so a number is not shown
    as ``#####``; a width the sheet states is kept."""
    low, high = sheet.fit_widths or _WIDTHS
    out: list[str] = []
    for index, column in enumerate(sheet.columns):
        width = sheet.widths.get(column.name)
        if width is None:
            head = min(headed[index] + 2, _HEAD_WIDTH) if headed else 0
            width = min(max(longest[index] + 2, head, low), high)
        if sheet.widen:
            width = max(width, min(longest[index] + 2, _MAX_WIDTH))
        out.append(
            f'<col min="{index + 1}" max="{index + 1}" '
            f'width="{float(width):g}" customWidth="1"/>'
        )
    return f"<cols>{''.join(out)}</cols>"


def _sheet_parts(
    sheet: Sheet,
    rows: Iterator[Sequence[object]],
    styles: _Styles,
    as_given: bool = False,
    with_widths: bool = True,
) -> Iterator[bytes]:
    _checked(sheet)
    rows = _limited(rows, MAX_SHEET_ROWS - int(sheet.header))
    view = ""
    if sheet.freeze_header and sheet.header:
        view = (
            '<sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
            'state="frozen"/></sheetView></sheetViews>'
        )
    if sheet.row_height:
        view += f'<sheetFormatPr defaultRowHeight="{float(sheet.row_height):g}"/>'
    count = 0
    head = ""
    if sheet.header:
        style = styles.index(None, sheet.header_style) if sheet.header_style else 0
        cells = "".join(_text_cell(_label(c), style) for c in sheet.columns)
        tall = sheet.header_height
        size = f' ht="{float(tall):g}" customHeight="1"' if tall else ""
        head = f"<row{size}>{cells}</row>"
        count = 1
    longest = [len(_label(c)) if sheet.header else 0 for c in sheet.columns]
    headed = [0] * len(sheet.columns)
    numbers = [sheet.formats.get(column.name) for column in sheet.columns]
    # The widths stand before the rows in the file, so the rows are written
    # aside first, compressed (a temporary folder may itself be memory): in
    # memory while small, then in a temporary file that goes when it is closed,
    # also when the writing fails or the reader of the stream goes away.
    with tempfile.SpooledTemporaryFile(max_size=_SPOOL) as aside:
        packed = gzip.GzipFile(fileobj=aside, mode="wb", compresslevel=1, mtime=0)
        for index, row in enumerate(rows):
            count += 1
            written: list[str] = []
            for place, (column, value, number) in enumerate(
                zip(sheet.columns, row, numbers, strict=True)
            ):
                written.append(
                    _cell(
                        column,
                        value,
                        number,
                        styles,
                        sheet.style(index, column.name) if sheet.style else None,
                        sheet.formulas[column.name].at(count)
                        if column.name in sheet.formulas
                        else None,
                        as_given,
                    )
                )
                lengths = headed if index < sheet.head_rows else longest
                lengths[place] = max(lengths[place], _shown_length(value, number))
            at = ""
            if as_given:
                # A fixed sheet says where each row and cell is: a bank's reader
                # may be stricter than Excel.
                at = f' r="{count}"'
                written = [
                    f'<c r="{_letters(place)}{count}"{cell.removeprefix("<c")}'
                    for place, cell in enumerate(written, start=1)
                ]
            packed.write(f"<row{at}>{''.join(written)}</row>".encode())
        packed.close()  # ends the compressed data; ``aside`` stays open
        stated = _columns_xml(sheet, longest, headed) if with_widths else ""
        yield (
            f'{_HEAD}<worksheet xmlns="{_MAIN}">{view}{stated}<sheetData>{head}'
        ).encode()
        aside.seek(0)
        with gzip.GzipFile(fileobj=aside, mode="rb") as unpacked:
            while block := unpacked.read(_CHUNK):
                yield block
    yield b"</sheetData>"
    if sheet.autofilter and sheet.header:
        yield f'<autoFilter ref="A1:{_letters(len(sheet.columns))}{count}"/>'.encode()
    if sheet.checks:
        checks = "".join(_check_xml(sheet, check) for check in sheet.checks)
        found = f'<dataValidations count="{len(sheet.checks)}">{checks}'
        yield f"{found}</dataValidations>".encode()
    yield b"</worksheet>"


def _workbook_chunks(
    sheets: Sequence[Sheet],
    *,
    row_limit: int,
    as_given: bool = False,
    with_widths: bool = True,
) -> Iterator[bytes]:
    """An Excel workbook. ``row_limit`` counts data rows across all sheets; a
    refusal raises part way, so a caller keeps only a stream that finished."""
    if not sheets:
        raise TabularRefused("a workbook needs a sheet")
    used = 0

    def counted(source: Iterable[Sequence[object]]) -> Iterator[Sequence[object]]:
        nonlocal used
        for row in source:
            used += 1
            if used > row_limit:
                raise TabularRefused(f"the export has more than {row_limit} rows")
            yield row

    styles = _Styles()
    drain = _Drain()
    with zipfile.ZipFile(drain, "w", zipfile.ZIP_DEFLATED) as book:  # type: ignore[call-overload]
        for name, body in _package(sheets).items():
            book.writestr(name, _HEAD + body)
        yield drain.take()  # the file starts before the rows are read
        for number, sheet in enumerate(sheets, start=1):
            with book.open(f"xl/worksheets/sheet{number}.xml", "w") as part:
                parts = _sheet_parts(
                    sheet, counted(sheet.rows), styles, as_given, with_widths
                )
                for piece in parts:
                    part.write(piece)
                    if drain.size >= _CHUNK:
                        yield drain.take()
        book.writestr("xl/styles.xml", styles.xml())
    yield drain.take()


def fixed_cell_value(value: object, kind: ColumnType) -> bool:
    """For ``list_export.export_fixed_workbook``: true when ``value`` is a number
    or a date its column writes as such; false when it must pass as text. Raises
    when Excel cannot hold it exactly."""
    if _real(value) and kind in _NUMBERS:
        if not _fits_excel(cell_text(value)):
            raise ValueError("a number Excel cannot hold exactly")
        return True
    if isinstance(value, date) and kind in (ColumnType.DATETIME, ColumnType.DATE):
        if _serial(value) is None:
            raise ValueError("a date Excel cannot hold")
        return True
    return False


def fixed_sheet(
    kinds: Sequence[ColumnType],
    rows: Iterable[Sequence[object]],
    formats: Sequence[str | None] | None,
    *,
    name: str,
    column_widths: Sequence[float | None] | None = None,
    widen: bool = False,
    head_rows: int = 0,
) -> Sheet:
    """A sheet of a workbook with text as given, for ``fixed_book``."""
    columns = [SourceColumn(str(i), kind) for i, kind in enumerate(kinds)]
    chosen = {
        column.name: code
        for column, code in zip(columns, formats or [None] * len(columns), strict=True)
        if code
    }
    stated = {
        column.name: width
        for column, width in zip(columns, column_widths or (), strict=False)
        if width is not None
    }
    wrapped = CellStyle(wrap=True)
    return Sheet(
        columns,
        rows,
        name=name,
        header=False,
        formats=chosen,
        widths=stated,
        widen=widen,
        head_rows=head_rows,
        style=(lambda row, _name: wrapped if row < head_rows else None)
        if head_rows
        else None,
    )


def fixed_book(
    sheets: Sequence[Sheet], *, row_limit: int, with_widths: bool = True
) -> bytes:
    """A workbook of ``fixed_sheet``s; ``row_limit`` counts across all of them."""
    chunks = _workbook_chunks(
        sheets, row_limit=row_limit, as_given=True, with_widths=with_widths
    )
    return b"".join(chunks)


def fixed_xlsx(
    kinds: Sequence[ColumnType],
    rows: Iterable[Sequence[object]],
    formats: Sequence[str | None] | None,
    *,
    name: str,
    row_limit: int,
    column_widths: Sequence[float | None] | None = None,
    with_widths: bool = True,
    widen: bool = False,
    head_rows: int = 0,
) -> bytes:
    """One sheet with text as given, for ``list_export.export_fixed_workbook``
    only, which checks every value and records why."""
    sheet = fixed_sheet(
        kinds,
        rows,
        formats,
        name=name,
        column_widths=column_widths,
        widen=widen,
        head_rows=head_rows,
    )
    return fixed_book([sheet], row_limit=row_limit, with_widths=with_widths)


#: The most columns of a template and the longest heading or example in it.
_TEMPLATE_COLUMNS = 500
_TEMPLATE_TEXT = 200


@dataclass(frozen=True, slots=True)
class TemplateColumn:
    """One column of an empty import template: its heading and, if wanted, one
    made-up example. Never a value from the app's data."""

    heading: str
    example: str | int | Decimal | date | None = None
    type: ColumnType = ColumnType.TEXT


def template_bytes(
    columns: Sequence[TemplateColumn],
    *,
    file_format: str = "csv",
    delimiter: str = ",",
    bom: bool = False,
    sheet_name: str = "Template",
) -> bytes:
    """A file of headings and at most one example row, as CSV or Excel, with the
    same formula and text rules as every export.

    It holds no data of the app, so it needs no gate: it takes column
    descriptions only, and there is no way to hand it rows or a query."""
    if file_format not in ("csv", "xlsx"):
        raise TabularRefused("the format is csv or xlsx")
    if not 0 < len(columns) <= _TEMPLATE_COLUMNS:
        raise TabularRefused(f"a template has 1 to {_TEMPLATE_COLUMNS} columns")
    for column in columns:
        if not isinstance(column, TemplateColumn):
            raise TabularRefused("a template takes column descriptions only")
        example = column.example
        if not isinstance(example, str | int | Decimal | date | type(None)):
            raise TabularRefused("an example is one plain value")
        if not isinstance(column.heading, str) or not column.heading.strip():
            raise TabularRefused("every column has a heading")
        if max(len(column.heading), len(cell_text(example))) > _TEMPLATE_TEXT:
            raise TabularRefused(f"over {_TEMPLATE_TEXT} characters in a template")
    described = [
        SourceColumn(str(i), column.type, column.heading)
        for i, column in enumerate(columns)
    ]
    examples = [column.example for column in columns]
    rows = [examples] if any(value is not None for value in examples) else []
    sheet = Sheet(described, rows, name=sheet_name)
    if file_format == "csv":
        return csv_bytes(sheet, row_limit=1, delimiter=delimiter, bom=bom)
    return xlsx_bytes([sheet], row_limit=1)


def xlsx_bytes(sheets: Sequence[Sheet], *, row_limit: int) -> bytes:
    """The whole workbook, or a refusal; never part of one."""
    return b"".join(_workbook_chunks(sheets, row_limit=row_limit))


def xlsx_chunks(
    columns: Sequence[SourceColumn],
    rows: Iterable[Sequence[object]],
    *,
    row_limit: int,
) -> Iterator[bytes]:
    """One sheet as byte chunks. A stream that raises has no end record, so what
    was received does not open as a workbook."""
    return _workbook_chunks([Sheet(columns, rows)], row_limit=row_limit)


__all__ = [
    "INCOMPLETE_MARK",
    "MAX_CELL",
    "SEPARATORS",
    "CellStyle",
    "Check",
    "CsvSection",
    "Formula",
    "Sheet",
    "TabularRefused",
    "TemplateColumn",
    "cell_text",
    "check_separator",
    "csv_bytes",
    "csv_chunks",
    "csv_sections",
    "fixed_cell_value",
    "fixed_xlsx",
    "template_bytes",
    "xlsx_bytes",
    "xlsx_chunks",
]
