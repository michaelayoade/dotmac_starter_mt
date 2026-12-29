"""Decoding bytes into rows, and resolving headings onto declared fields.

Ported from ERP's `finance/import_export/base.py` — its alias resolution,
auto-mapping and preview, and Sub's row ceiling — with the accounting
vocabulary left behind in ERP where it belongs (ADR-0025 § 5).

Pure: no database, no file access, no domain. Callers hand in bytes they
already fetched through `dotmac-files`.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from dotmac_imports import _native
from dotmac_imports.contracts import (
    DEFAULT_MAX_ROWS,
    ColumnMapping,
    FieldSet,
    MalformedSource,
    Preview,
    SourceDocument,
    SourceLayout,
    UnmappedRequiredField,
    normalize_column,
)

# How many decoded rows a preview shows an operator. Enough to see that a
# mapping is right, small enough that a preview never becomes an import.
PREVIEW_ROWS: int = 5

# Native transformations receive bounded partitions, not a second full-file
# tree of raw rows. The public legacy decoder still returns its documented
# bounded tuple; the large-import owner streams durable source partitions.
_NATIVE_BATCH_ROWS: int = 200

# Excel and Numbers write a UTF-8 BOM into exported CSV, which lands on the
# first heading and silently makes it a column nothing matches. `utf-8-sig`
# strips it when present and is identical to `utf-8` when it is not.
_SEPARATORS = (",", ";", "\t", "|")
_BOM_TOLERANT = {"utf-8": "utf-8-sig", "utf8": "utf-8-sig"}


class RowCeilingExceeded(MalformedSource):
    """More rows than the reader was allowed; the headings were read."""

    def __init__(self, ceiling: int, columns: tuple[str, ...]) -> None:
        self.columns = columns
        super().__init__(f"source exceeds the {ceiling}-row ceiling for one run")


def unreadable_row(line: int, reason: csv.Error) -> MalformedSource:
    """The refusal for a row the reader stops at, nearly always over its quotes.

    Every reader here is strict: a lenient one lets a quote that is never closed
    swallow the rows after it without a word.
    """
    said = f"the row that starts on line {line} cannot be read as CSV ({reason})"
    if "field limit" in str(reason):
        return MalformedSource(said)
    return MalformedSource(f"{said}; check its quotation marks")


def _columns(reader: Iterator[list[str]]) -> tuple[str, ...]:
    try:
        headings = next(reader)
    except StopIteration:
        raise MalformedSource("source has no header row") from None
    except csv.Error as exc:
        raise unreadable_row(1, exc) from None
    except UnicodeDecodeError:
        raise MalformedSource("source cannot be decoded as declared CSV") from None
    columns = tuple(heading.strip() for heading in headings)
    if not any(columns):
        raise MalformedSource("source header row is empty")
    first: dict[str, str] = {}
    for column in filter(None, columns):
        name = normalize_column(column)
        if name in first:
            raise MalformedSource(
                f'the headings "{first[name]}" and "{column}" mean the same column; '
                "keep one of them"
            )
        first[name] = column
    return columns


def csv_rows(
    lines: Iterable[str], delimiter: str, *, keep_all: bool = False
) -> tuple[tuple[str, ...], Iterator[tuple[int, int, list[str], dict[str, str]]]]:
    """The headings, then each row that says something: the line it starts on, the
    row a spreadsheet shows for it (the heading is 1, empty rows count, and a
    cell with line breaks stays one row), its cells and its values by heading.

    An import leaves out what stands under an empty heading. With `keep_all`
    that is refused, and only empty cells may go past the last heading.
    """
    reader = csv.reader(lines, delimiter=delimiter, strict=True)
    columns = _columns(reader)

    def rows() -> Iterator[tuple[int, int, list[str], dict[str, str]]]:
        line = reader.line_num + 1
        try:
            for number, raw in enumerate(reader, start=2):
                values = [value.strip() for value in raw]
                extra = values[len(columns) :]
                if any(extra) if keep_all else extra:
                    raise MalformedSource(
                        f"the row that starts on line {line} has more cells than "
                        "there are headings"
                    )
                if any(values):
                    row = dict.fromkeys(filter(None, columns), "")
                    for column, value in zip(columns, values, strict=False):
                        if column:
                            row[column] = value
                        elif value and keep_all:
                            raise MalformedSource(
                                f"the row that starts on line {line} has a value "
                                "in a column without a heading"
                            )
                    yield line, number, values, row
                line = reader.line_num + 1
        except csv.Error as exc:
            raise unreadable_row(line, exc) from None
        except UnicodeDecodeError:
            raise MalformedSource("source cannot be decoded as declared CSV") from None

    return columns, rows()


@dataclass(frozen=True, slots=True)
class CsvRow:
    """One row, and the line of the file it starts on."""

    line: int
    values: dict[str, str]


@dataclass(frozen=True, slots=True)
class CsvTable:
    columns: tuple[str, ...]
    rows: tuple[CsvRow, ...]
    delimiter: str


def _separator(text: str) -> str:
    """The one separator that divides the heading line; never a guess."""
    found: list[str] = []
    broken: csv.Error | None = None
    for delimiter in _SEPARATORS:
        lines = io.StringIO(text, newline="")
        try:
            headings = next(csv.reader(lines, delimiter=delimiter, strict=True), [])
        except csv.Error as exc:
            if "field limit" in str(exc):  # says nothing about the separator
                raise unreadable_row(1, exc) from None
            broken = exc
            continue
        # A quotation mark left in a heading: divided inside a quoted one.
        if any('"' in heading for heading in headings):
            broken = broken or csv.Error("a quotation mark inside a heading")
        elif len(headings) > 1:
            found.append(delimiter)
    if len(found) > 1:
        raise MalformedSource(
            "the heading line can be divided in more than one way; say which "
            "separator the file uses"
        )
    if not found and broken:
        raise unreadable_row(1, broken)
    return found[0] if found else ","


def read_csv(
    data: bytes | str,
    *,
    delimiter: str | None = None,
    encoding: str = "utf-8",
    max_rows: int = DEFAULT_MAX_ROWS,
) -> CsvTable:
    """Read a whole CSV without a run, for a caller with its own bookkeeping.

    Every value is a trimmed string and blank rows are left out. Nothing else is
    left out: a value without a heading refuses the file. Without a `delimiter`
    it is found from the heading line, and refused when that is not clear.
    """
    if max_rows <= 0:
        raise MalformedSource("max_rows must be positive")
    if isinstance(data, bytes):
        try:
            data = data.decode(_BOM_TOLERANT.get(encoding.lower(), encoding))
        except (UnicodeDecodeError, LookupError):
            raise MalformedSource(f"cannot decode source as {encoding}") from None
    data = data.removeprefix("\ufeff")
    if delimiter is None:
        delimiter = _separator(data)
    columns, found = csv_rows(io.StringIO(data, newline=""), delimiter, keep_all=True)
    rows: list[CsvRow] = []
    for line, _, _, values in found:
        if len(rows) == max_rows:
            raise MalformedSource(
                f"source exceeds the {max_rows}-row ceiling for one run"
            )
        rows.append(CsvRow(line, values))
    return CsvTable(columns, tuple(rows), delimiter)


def decode(
    data: bytes, *, source: SourceDocument, max_rows: int = DEFAULT_MAX_ROWS
) -> tuple[tuple[str, ...], tuple[dict[str, str], ...]]:
    """Decode stored bytes into headings and raw rows.

    Only `SourceLayout.CSV` is decodable in this release. A spreadsheet decoder
    is a separate adapter that arrives with the first adopter whose environment
    already carries the library and whose parity tests come with it; refusing
    loudly is better than shipping an untested one.
    """
    if source.layout is not SourceLayout.CSV:
        raise MalformedSource(
            f"layout {source.layout.value!r} has no decoder in this release — "
            "only CSV is decodable; a spreadsheet decoder ships with the "
            "adopter that needs it"
        )
    return decode_csv(
        data,
        delimiter=source.delimiter,
        encoding=source.encoding,
        max_rows=max_rows,
    )


def decode_csv(
    data: bytes,
    *,
    delimiter: str = ",",
    encoding: str = "utf-8",
    max_rows: int = DEFAULT_MAX_ROWS,
) -> tuple[tuple[str, ...], tuple[dict[str, str], ...]]:
    """Headings and rows, with every value a string.

    Coercion is the domain's job: a validator that receives `"0012"` can decide
    it is an account code, and one that receives an int cannot decide it was
    ever anything else.
    """
    columns, rows, _ = _decode_csv_rows(
        data, delimiter=delimiter, encoding=encoding, max_rows=max_rows
    )
    return columns, rows


def _decode_csv_rows(
    data: bytes,
    *,
    delimiter: str,
    encoding: str,
    max_rows: int,
    mapping: ColumnMapping | None = None,
    heading_row: int = 1,
) -> tuple[tuple[str, ...], tuple[dict[str, str], ...], tuple[int, ...]]:
    if max_rows <= 0:
        raise MalformedSource("max_rows must be positive")
    try:
        text = data.decode(_BOM_TOLERANT.get(encoding.lower(), encoding))
    except (UnicodeDecodeError, LookupError) as exc:
        raise MalformedSource(f"cannot decode source as {encoding}: {exc}") from exc

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        for _ in range(heading_row - 1):  # what a bank writes above the headings
            next(reader)
        headings = next(reader)
    except StopIteration:
        raise MalformedSource("source has no header row") from None
    except csv.Error as exc:
        raise unreadable_row(heading_row, exc) from exc

    columns = tuple(heading.strip() for heading in headings)
    if not any(columns):
        raise MalformedSource("source header row is empty")
    duplicates = _duplicates(normalize_column(column) for column in columns if column)
    if duplicates:
        raise MalformedSource(
            f"duplicate heading(s) {sorted(duplicates)} — two columns that "
            "normalise to one name make every mapped value ambiguous"
        )

    if mapping is None:
        keys = [column for column in columns if column]
        projection = [index for index, column in enumerate(columns) if column]
    else:
        indices = {column: index for index, column in enumerate(columns) if column}
        keys = [field for field, _ in mapping.pairs]
        projection = [indices.get(column, len(columns)) for _, column in mapping.pairs]

    rows: list[dict[str, str]] = []
    numbers: list[int] = []
    number = heading_row  # the heading
    try:
        finished = False
        while not finished:
            batch: list[tuple[int, list[bytes]]] = []
            parse_error: csv.Error | None = None
            for _ in range(min(_NATIVE_BATCH_ROWS, max_rows - len(rows) + 1)):
                read = reader.line_num
                try:
                    values = next(reader)
                except StopIteration:
                    finished = True
                    break
                except csv.Error as exc:
                    # Validate already decoded rows before reporting a later
                    # parse refusal: the legacy contract reports the FIRST bad
                    # row, even when a native batch reads ahead.
                    parse_error = exc
                    break
                number += 1
                # The same test for an empty row as the native code's.
                if any(value.strip() for value in values):
                    numbers.append(number)
                batch.append(
                    (
                        number,
                        [value.encode("utf-8", "surrogatepass") for value in values],
                    )
                )
            try:
                normalized = _native.normalize_rows(
                    len(columns),
                    batch,
                    min(max_rows - len(rows), len(batch)),
                    projection,
                )
            except ValueError as exc:
                if str(exc) == "row limit exceeded":
                    raise RowCeilingExceeded(max_rows, columns) from None
                raise MalformedSource(str(exc)) from None
            rows.extend(
                dict(
                    zip(
                        keys,
                        (value.decode("utf-8", "surrogatepass") for value in row),
                        strict=True,
                    )
                )
                for row in normalized
            )
            if parse_error is not None:
                raise parse_error
    except csv.Error as exc:
        raise unreadable_row(read + 1, exc) from exc
    if len(numbers) != len(rows):
        raise MalformedSource("the rows of the source could not be numbered")
    return columns, tuple(rows), tuple(numbers)


def _decode_mapped(
    data: bytes,
    *,
    source: SourceDocument,
    mapping: ColumnMapping,
    fields: FieldSet,
    max_rows: int = DEFAULT_MAX_ROWS,
    heading_row: int = 1,
) -> tuple[tuple[dict[str, str], ...], tuple[int, ...], tuple[str, ...]]:
    """Fuse raw-row normalization and declared projection for the run owner.

    Returns the rows, their spreadsheet numbers and the unused headings.
    """
    if source.layout is not SourceLayout.CSV:
        # Keep the public decoder's refusal; no additional format is inferred.
        decode(data, source=source)
        raise AssertionError("unsupported decoder returned")
    columns, rows, numbers = _decode_csv_rows(
        data,
        delimiter=source.delimiter,
        encoding=source.encoding,
        max_rows=max_rows,
        mapping=mapping,
        heading_row=heading_row,
    )
    missing = fields.required_names - mapping.fields
    if missing:
        raise UnmappedRequiredField(
            f"required field(s) {sorted(missing)} have no source column"
        )
    return rows, numbers, unused_columns(columns, mapping)


#: A heading is never further down than this.
MAX_HEADING_ROW: int = 50


def headings_of(
    data: bytes, *, heading_row: int = 1, delimiter: str | None = None
) -> tuple[str, tuple[str, ...]]:
    """The separator and the headings of a UTF-8 file, for matching them."""
    if not 1 <= heading_row <= MAX_HEADING_ROW:
        raise MalformedSource(f"the headings are in row 1 to {MAX_HEADING_ROW}")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise MalformedSource(
            "the file is not UTF-8; save it as CSV UTF-8 or as .xlsx"
        ) from None
    lines = io.StringIO(text, newline="")
    for _ in range(heading_row - 1):
        lines.readline()
    heading_line = lines.readline()
    if delimiter is None:
        delimiter = _separator(heading_line)
    columns, _ = csv_rows(io.StringIO(heading_line, newline=""), delimiter)
    return delimiter, columns


def auto_map(columns: Sequence[str], fields: FieldSet) -> ColumnMapping:
    """Resolve source headings onto declared fields by name and alias.

    A heading that resolves to nothing is simply unmapped — not an error. A
    source system exporting twelve columns when the domain declares four is the
    normal case, not a malformed file.
    """
    pairs: list[tuple[str, str]] = []
    taken: set[str] = set()
    for column in columns:
        if not column:
            continue
        field = fields.field_for(column)
        if field is None or field in taken:
            continue
        taken.add(field)
        pairs.append((field, column))
    return ColumnMapping(tuple(sorted(pairs)))


def preview(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    fields: FieldSet,
    *,
    mapping: ColumnMapping | None = None,
) -> Preview:
    """What an operator confirms before a run exists.

    Reports what is unmapped and what is missing rather than refusing: the
    operator's next action is to correct the mapping, and a refusal with no
    inventory of the problem makes that guesswork.
    """
    resolved = mapping if mapping is not None else auto_map(columns, fields)
    named = {column for column in columns if column}
    unknown = tuple(
        sorted(column for _, column in resolved.pairs if column not in named)
    )
    if unknown:
        raise UnmappedRequiredField(
            f"mapping names source column(s) {list(unknown)} that the document "
            "does not have"
        )
    return Preview(
        columns=tuple(columns),
        mapping=resolved,
        unmapped_columns=unused_columns(columns, resolved),
        missing_required_fields=tuple(sorted(fields.required_names - resolved.fields)),
        sample=tuple(
            tuple(sorted(apply_mapping(row, resolved).items()))
            for row in rows[:PREVIEW_ROWS]
        ),
    )


def unused_columns(columns: Sequence[str], mapping: ColumnMapping) -> tuple[str, ...]:
    """The headings no field takes, in file order."""
    taken = {column for _, column in mapping.pairs}
    return tuple(column for column in columns if column and column not in taken)


def apply_mapping(row: Mapping[str, str], mapping: ColumnMapping) -> dict[str, str]:
    """One raw row projected onto declared field names."""
    return {field: row.get(column, "") for field, column in mapping.pairs}


def mapped_rows(
    rows: Sequence[Mapping[str, str]], mapping: ColumnMapping, fields: FieldSet
) -> Iterator[dict[str, str]]:
    """Every row projected onto declared fields, required fields checked once.

    Checked here rather than per row because a missing required *field* is a
    property of the mapping: reporting it as N row errors would bury one
    operator mistake under one error per line of the file.
    """
    missing = fields.required_names - mapping.fields
    if missing:
        raise UnmappedRequiredField(
            f"required field(s) {sorted(missing)} have no source column"
        )
    for row in rows:
        yield apply_mapping(row, mapping)


def _duplicates(values: Iterator[str]) -> set[str]:
    seen: set[str] = set()
    repeated: set[str] = set()
    for value in values:
        if value in seen:
            repeated.add(value)
        seen.add(value)
    return repeated


__all__ = [
    "PREVIEW_ROWS",
    "CsvRow",
    "CsvTable",
    "apply_mapping",
    "auto_map",
    "decode",
    "decode_csv",
    "mapped_rows",
    "preview",
    "read_csv",
]
