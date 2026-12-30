"""The module's own .xlsx reader beside openpyxl, on made-up files. openpyxl is
the reference here only; nothing that runs imports it."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import openpyxl
import pytest
from dotmac_imports.values import FORMULA_CELL
from dotmac_imports.workbook import open_workbook

HEAD = ["Code", "Text", "Whole", "Part", "Day", "Moment", "Flag"]
FILES: dict[str, list[list[Any]]] = {
    "plain": [
        HEAD,
        ["007", "Ada", 1, 0.1, date(2026, 1, 31), datetime(2026, 2, 1, 13, 5), True],
        ["A-2", " spaced ", -5, -1234567.89, date(1999, 12, 31), None, False],
    ],
    "gaps": [
        HEAD,
        [],
        [None, None, 0, 100.0, None, datetime(2026, 3, 1), None],
        [],
        ["z", None, None, None, None, None, None],
    ],
    "words": [
        HEAD,
        ["\u00e9\u00e8", 'quote " , ;', 123456789012, 2.5, date(2000, 2, 29)],
        ["line\nbreak", "\u20a6 100", 7, 1e-07, date(1900, 3, 1)],
    ],
    "formulas": [HEAD, ["=1+1", "=A2", 3, "=B2", None, None, None]],
}


def expected(value: Any) -> str:
    """What the module writes for the value openpyxl reads."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        if value.hour or value.minute or value.second:
            return value.isoformat()
        return value.date().isoformat()
    if isinstance(value, int | float):
        return format(Decimal(format(float(value), ".15g")), "f")
    if value.startswith("="):
        return FORMULA_CELL
    return value


@pytest.mark.parametrize("name", sorted(FILES))
def test_both_readers_see_the_same_cells(name: str) -> None:
    made = openpyxl.Workbook()
    page = made.active
    for r, line in enumerate(FILES[name], 1):
        for c, value in enumerate(line, 1):
            if value is not None:
                page.cell(r, c, value)
    out = io.BytesIO()
    made.save(out)
    data = out.getvalue()
    opened = open_workbook(data)
    ours = list(
        csv.reader(io.StringIO(opened.to_csv(opened.sheet()).decode(), newline=""))
    )
    reference = openpyxl.load_workbook(io.BytesIO(data), read_only=False).active
    theirs = [[expected(cell.value) for cell in row] for row in reference.iter_rows()]

    def trimmed(lines: list[list[str]]) -> list[list[str]]:
        cut = []
        for line in lines:
            while line and line[-1] == "":
                line = line[:-1]
            cut.append(line)
        return cut

    ours, theirs = trimmed(ours), trimmed(theirs)
    assert ours[0] == [*HEAD]
    assert ours == theirs
