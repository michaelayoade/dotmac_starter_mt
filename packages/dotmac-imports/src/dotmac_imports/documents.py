"""A record and its lines as an export gives them: read as one file.

An export with lines holds the records first and then each kind of line, as CSV
blocks with an empty row between, or a sheet each. A line names its record in
the column headed by its link, with the record's ``Id``. `flatten` turns that
into the form an import reads: one row per line, the record's cells repeated,
so that one record is one save, previewed and refused as any other.

The ``Id`` only ties rows of the file together: nothing is saved with it.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass

from dotmac_imports.contracts import MalformedSource

#: The heading of the record's own id, as every export writes it.
ID = "Id"
#: The field that says which rows are one record, where no number does.
DOCUMENT = "document"


@dataclass(frozen=True, slots=True)
class LineForm:
    """One kind of line: its name, and the heading of its link to the record."""

    name: str
    link: str
    #: The heading of the line's number: the import numbers lines itself.
    number: str = ""


@dataclass(frozen=True, slots=True)
class DocumentForm:
    lines: tuple[LineForm, ...]
    #: Whether the file has to say which rows are one record in ``document``.
    needs_document: bool


Block = Sequence[Sequence[str]]


#: Where a row stood: the sheet ('' for a CSV) and the row in it.
Place = tuple[str, int]


def blocks(
    data: bytes,
    delimiter: str,
    *,
    sheet: str = "",
    places: list[list[Place]] | None = None,
) -> list[list[list[str]]]:
    """The file's blocks: rows between empty rows. ``places`` is filled with
    where each row of each block stood."""
    text = data.decode("utf-8-sig")
    found: list[list[list[str]]] = [[]]
    stood: list[list[Place]] = [[]]
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    for number, row in enumerate(reader, 1):
        if not any(cell.strip() for cell in row):
            if found[-1]:
                found.append([])
                stood.append([])
            continue
        found[-1].append(row)
        stood[-1].append((sheet, number))
    if places is not None:
        places.extend(part for part in stood if part)
    return [block for block in found if block]


def _line_of(headings: Sequence[str], form: DocumentForm) -> LineForm | None:
    held = [line for line in form.lines if line.link in headings]
    if len(held) > 1:
        raise MalformedSource("a part of the file could be lines of two kinds")
    return held[0] if held else None


def is_document(parts: Sequence[Block], form: DocumentForm) -> bool:
    """Whether the file holds records and, after them, their lines."""
    return (
        len(parts) > 1
        and ID in parts[0][0]
        and all(_line_of(part[0], form) is not None for part in parts[1:])
    )


def flatten(
    parts: Sequence[Block],
    form: DocumentForm,
    *,
    stood: Sequence[Sequence[Place]] = (),
    places: list[Place] | None = None,
) -> bytes:
    """The one file an import reads, as UTF-8 CSV. Refuses what it can't tie.

    ``stood`` says where the parts' rows were (`blocks`); ``places`` is filled
    with the place of each row written: the line's, else the record's."""
    if not is_document(parts, form):
        raise MalformedSource("the file doesn't hold records and then their lines")
    head, *rows = (list(row) for row in parts[0])
    head = [cell.strip() for cell in head]
    at = head.index(ID)
    records: dict[str, list[str]] = {}
    own_place: dict[str, Place] = {}
    for number, row in enumerate(rows, 1):
        cells = (row + [""] * len(head))[: len(head)]
        key = cells[at].strip()
        if not key:
            raise MalformedSource(f"a record has no {ID}")
        if key in records:
            raise MalformedSource(f"two records have the same {ID}")
        records[key] = cells[:at] + cells[at + 1 :]
        if stood:
            own_place[key] = stood[0][number]
    own = head[:at] + head[at + 1 :]
    names = list(own)
    if form.needs_document and DOCUMENT not in names:
        names.append(DOCUMENT)
    taken: dict[str, list[list[tuple[int, str]]]] = {key: [] for key in records}
    line_places: dict[str, list[Place]] = {key: [] for key in records}
    for part_number, part in enumerate(parts[1:], 1):
        headings = [cell.strip() for cell in part[0]]
        line = _line_of(headings, form)
        assert line is not None
        tie = headings.index(line.link)
        columns = []
        for index, heading in enumerate(headings):
            if heading in {line.link, ID, line.number}:
                continue
            column = f"{line.name}: {heading}"
            if column in names:
                raise MalformedSource(f"the lines of {line.name} are given twice")
            columns.append((index, len(names)))
            names.append(column)
        for number, row in enumerate(part[1:], 1):
            cells = row + [""] * len(headings)
            key = cells[tie].strip()
            if key not in taken:
                raise MalformedSource(f"a line of {line.name} belongs to no record")
            taken[key].append([(to, cells[index]) for index, to in columns])
            if stood:
                line_places[key].append(stood[part_number][number])
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(names)
    for key, cells in records.items():
        for at_line, filled in enumerate(taken[key] or [[]]):
            row = cells + [""] * (len(names) - len(cells))
            if form.needs_document:
                row[names.index(DOCUMENT)] = key
            for to, value in filled:
                row[to] = value
            writer.writerow(row)
            if places is not None and stood:
                held = line_places[key]
                places.append(held[at_line] if held else own_place[key])
    return out.getvalue().encode("utf-8")


__all__ = [
    "DOCUMENT",
    "ID",
    "DocumentForm",
    "LineForm",
    "Place",
    "blocks",
    "flatten",
    "is_document",
]
