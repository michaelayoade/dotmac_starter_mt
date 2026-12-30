"""Reading an old-format workbook (.xls), with the limits and the strict reading
of the newer one (`dotmac_imports.workbook`).

The reader is xlrd, the optional extra `xls`; without it the file is refused.
xlrd runs no macro and follows no link, but it hands over the stored result of a
formula as if it had been typed, so the formula records of the sheet are read
here and those cells marked. A time limit is checked between steps; xlrd's own
reading of one sheet cannot be interrupted and is bounded by the size limit.
"""

from __future__ import annotations

import io
import struct
import time
from decimal import Decimal
from typing import Any, Final

from dotmac_imports import workbook
from dotmac_imports.contracts import MalformedSource

NO_READER_MESSAGE: Final = (
    "an .xls file cannot be read here; save it as .xlsx and upload again"
)
_UNREADABLE: Final = "the file is not a readable workbook"
_BOF: Final = frozenset({0x0009, 0x0209, 0x0409, 0x0809})
_EOF: Final = 0x000A
_FORMULA: Final = frozenset({0x0006, 0x0206, 0x0406})


class OldWorkbook(workbook.Workbook):
    """One uploaded .xls file, checked on opening. A sheet's `part` is its
    number in the file."""

    def __init__(self, data: bytes) -> None:
        if len(data) > workbook.MAX_FILE_BYTES:
            raise MalformedSource("the file is too large")
        try:
            import xlrd
        except ImportError:
            raise MalformedSource(NO_READER_MESSAGE) from None
        self._xlrd: Any = xlrd
        self._deadline = time.monotonic() + workbook.MAX_SECONDS
        try:
            self._book: Any = xlrd.open_workbook(
                file_contents=data,
                on_demand=True,
                ragged_rows=True,
                # What it would print can quote the file.
                logfile=io.StringIO(),
            )
            names = self._book.sheet_names()
            hidden = self._book._sheet_visibility
        except xlrd.XLRDError as exc:
            if "encrypted" in str(exc):
                raise MalformedSource(workbook.PASSWORD_MESSAGE) from None
            raise MalformedSource(_UNREADABLE) from None
        except Exception:
            # Whatever a damaged file raises; its text could quote a cell.
            raise MalformedSource(_UNREADABLE) from None
        if len(names) > workbook.MAX_SHEETS:
            raise MalformedSource("the workbook has too many sheets")
        self._date1904 = self._book.datemode == 1
        self.sheets = tuple(
            workbook.Sheet(name[:120], str(number))
            for number, name in enumerate(names)
            if not hidden[number]
        )
        self._time()

    def rows(
        self, sheet: workbook.Sheet, *, limit: int | None = None
    ) -> list[tuple[int, dict[int, tuple[str, str]]]]:
        number = int(sheet.part)
        try:
            page = self._book.sheet_by_index(number)
            formulas = self._formulas(number)
            length = max(page.nrows, max(formulas, default=-1) + 1)
        except MalformedSource:
            raise
        except Exception:
            raise MalformedSource(_UNREADABLE) from None
        rows: list[tuple[int, dict[int, tuple[str, str]]]] = []
        for index in range(length):
            self._time()
            cells: dict[int, tuple[str, str]] = {}
            width = page.row_len(index) if index < page.nrows else 0
            for column in range(width):
                read = self._value(
                    page.cell_type(index, column), page.cell_value(index, column)
                )
                if read is not None:
                    cells[column + 1] = read
            for column in formulas.get(index, ()):
                cells[column + 1] = ("formula", "")
            if not cells:
                continue
            if max(cells) > workbook.MAX_COLUMNS:
                raise MalformedSource("the sheet has too many columns")
            rows.append((index + 1, cells))
            if limit is not None and len(rows) >= limit:
                break
        return rows

    def _value(self, kind: int, value: Any) -> tuple[str, str] | None:
        xlrd = self._xlrd
        if kind == xlrd.XL_CELL_TEXT:
            if len(value) > workbook.MAX_CELL_TEXT:
                raise MalformedSource("a cell of the workbook is too long")
            return ("text", value) if value.strip() else None
        if kind == xlrd.XL_CELL_BOOLEAN:
            return ("boolean", "true" if value else "false")
        if kind == xlrd.XL_CELL_ERROR:
            return ("error", xlrd.error_text_from_code.get(value, "#VALUE!"))
        if kind not in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
            return None
        number = Decimal(format(float(value), ".15g"))
        if not number.is_finite():
            raise MalformedSource(_UNREADABLE)
        if kind == xlrd.XL_CELL_DATE:
            return ("date", self._serial(Decimal(repr(float(value)))))
        return ("number", format(number, "f"))

    def _formulas(self, number: int) -> dict[int, set[int]]:
        """The cells of one sheet that hold a formula: row to columns."""
        memory = self._book.mem
        at = self._book._sh_abs_posn[number]
        found: dict[int, set[int]] = {}
        depth = 0
        while at + 4 <= len(memory):
            code, size = struct.unpack("<HH", memory[at : at + 4])
            if code in _BOF:
                depth += 1
            elif code == _EOF:
                depth -= 1
                if depth <= 0:
                    return found
            elif code in _FORMULA and depth == 1 and size >= 4:
                row, column = struct.unpack("<HH", memory[at + 4 : at + 8])
                found.setdefault(row, set()).add(column)
            at += 4 + size
        raise MalformedSource(_UNREADABLE)


__all__ = ["NO_READER_MESSAGE", "OldWorkbook"]
