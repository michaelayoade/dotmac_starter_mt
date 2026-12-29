"""Exports from a data object: the data object, a layout and a file type.

``export_dataset`` is the one way such a file is made. It passes the same gate as
every export (``list_export``): the right, the row limit and the audit line.

* **Rights:** the data object's read right AND its export right, and the right of
  every field used. One missing refuses the whole file.
* **One snapshot:** the rows are counted and read in one REPEATABLE READ
  transaction. A file holds every counted row and every chosen record, or there
  is no file.
* **File kinds:** a layout is for a data object, or for a ``FileKind`` that the
  object feeds (``FileFeed``). The kind's exact fields stand in such a layout
  exactly once, each alone in its column; rights and audit use the object's own
  fields.
* **Read back:** a CSV or Excel file is read again before it is handed out. The
  number of lines, every column that is simply its field and every exact field
  must say what the data object said.
* **Audit:** the line names the layout, its version and the SHA-256 of the file.
* **Lines above the table:** a layout may stand one of ``LINE_VALUES`` in braces
  there, never over a field carried exactly. Month and period come from the
  period asked, the organisation from the tenant.

A list without a stored layout is written as the data object declares it, with
formula protection.

* **Related fields:** ``<link>.<field>`` of a declared ``related`` record, when
  the person may read AND export that data; an unseen record leaves it empty.
* **Parts:** further data in the same file, each with its own layout or fields:
  a sheet each, or CSV blocks with an empty line between. A dataset with
  ``lines_of`` holds exactly the lines of the file's own records, read after
  them in the same snapshot. Every part asks its own rights; the row limit
  counts all parts together.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID
from xml.etree import ElementTree

from sqlalchemy import select, text

from dotmac_kernel import private_reads
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    installed_datasets,
    installed_file_feeds,
)
from dotmac_kernel.datasets import (
    STAFF,
    ColumnType,
    Dataset,
    DatasetQuery,
    FileFeed,
    FileKind,
    RelatedColumns,
    SourceColumn,
    Use,
    Viewer,
    shown_word,
    value_refusal,
)
from dotmac_kernel.display import load_display
from dotmac_kernel.list_export import (
    ExportChanged,
    ExportForbidden,
    ExportRefused,
    ExportResult,
    ExportTooLarge,
    _CellRefused,
    _file_name,
    _fixed_text,
    _Gate,
    _pdf,
    safe_cell,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.point_calls import said_during
from dotmac_kernel.tabular import TabularRefused, check_separator

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from dotmac_kernel.lists import ListContext

#: What may stand in braces in a line above the table, and nothing else.
LINE_VALUES: Final = ("organisation", "month", "month_short", "month_year", "period")
_LINE_VALUE: Final = re.compile(r"\{(" + "|".join(LINE_VALUES) + r")\}")
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
#: The rows asked of a reader at a time.
_PAGE: Final = 500
_CODE: Final = re.compile(r"[a-z][a-z0-9_.-]{0,119}")
_STALE: Final = "the records changed since they were shown"
_NUMBERS: Final = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
_EPOCH: Final = date(1899, 12, 30)
_EXCEL_DAY: Final = datetime(1899, 12, 30)
#: Excel's serials are only right from this day.
_FIRST_DATE: Final = date(1900, 3, 1)
_UNCLEAN: Final = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff]")
_DIGITS: Final = re.compile(r"[0-9]+")
#: A cell kept by Excel: empty, or digits.
_KEPT: Final = re.compile(r'(="[0-9]+")?')
#: An exact amount as a file says it.
_AMOUNT: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?")
#: The Excel formats an exact field may have: they show the whole value (a number
#: format only with no more decimals than it has, which ``one`` checks).
_WHOLE_NUMBER: Final = re.compile(r"@|(#,##)?0+(\.0+)?")
_DATE_PART: Final = r"(dd?|m{1,4}|yyyy)"
_WHOLE_DATE: Final = re.compile(
    _DATE_PART + r"([-/. ]?)" + _DATE_PART + r"\2" + _DATE_PART
)
_CLOCK: Final = " hh:mm:ss"
_SHEET: Final = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_XLSX_TYPE: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_TYPES: Final = {"csv": "text/csv; charset=utf-8", "xlsx": _XLSX_TYPE}


@dataclass(frozen=True, slots=True)
class LayoutColumn:
    """One column of a layout.

    ``fields`` names every field of the data object the cell draws on. Without
    ``cell`` the column is its one field as it is. ``cell`` gets the row (only
    ``fields``) and the line number, from 1."""

    heading: str
    fields: tuple[str, ...] = ()
    cell: Callable[[Mapping[str, object], int], object] | None = None
    #: An Excel number format.
    number_format: str | None = None
    width: float | None = None
    #: What a rule gives, so that a workbook writes a number or a date as one;
    #: ``None`` is text. A column that is simply its field takes the field's.
    type: ColumnType | None = None
    #: Text of digits a spreadsheet must not read as a number: written
    #: ``="<digits>"``. Only such a cell is left unprotected; anything else is
    #: refused. CSV only.
    kept_by_excel: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", tuple(self.fields))
        if self.cell is None and len(self.fields) != 1:
            raise ValueError("a column without a rule is exactly one field")


@dataclass(frozen=True, slots=True)
class ExportLayout:
    """One published version of a layout, for one file type."""

    code: str
    version: int
    #: What it is for: a data object's code, or a file kind (no dot). The
    #: fields of its columns are that one's.
    data: str
    file_type: str
    columns: tuple[LayoutColumn, ...]
    delimiter: str = ","
    heading: bool = True
    #: Lines written before the heading, fixed text only.
    above: tuple[tuple[str, ...], ...] = ()
    sheet_name: str = "Sheet1"
    filename: str = ""
    #: Why text is written exactly as it is, with no formula protection: the
    #: receiver requires it. Empty keeps the protection. Audited.
    as_given_reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        object.__setattr__(self, "above", tuple(tuple(line) for line in self.above))
        if not _CODE.fullmatch(self.code):
            raise ValueError("a layout code is lowercase")
        if type(self.version) is not int or self.version < 1:
            raise ValueError("a layout version is a whole number from 1")
        if not self.columns:
            raise ValueError("a layout needs a column")
        check_separator(self.delimiter)


@dataclass(frozen=True, slots=True)
class _Table:
    headings: list[str]
    columns: tuple[LayoutColumn, ...]
    #: The declared type of each column; a computed column is text.
    kinds: list[ColumnType]
    #: The field of a column that is one field as it is.
    sources: list[SourceColumn | None]
    #: The places of the columns carried exactly (a file kind's).
    exact: set[int]
    #: Lines before everything else: what the file does not hold, and why.
    first: tuple[str, ...] = ()


def line_values(text: str) -> tuple[str, ...]:
    """The names of ``LINE_VALUES`` standing in ``text``."""
    return tuple(_LINE_VALUE.findall(text))


def _asked_above(above: Sequence[Sequence[str]]) -> set[str]:
    return {name for line in above for cell in line for name in line_values(cell)}


def _over_exact(above: Sequence[Sequence[str]], exact: set[int]) -> bool:
    return any(
        place in exact and line_values(cell)
        for line in above
        for place, cell in enumerate(line)
    )


def _period_refusal(names: set[str], start: date | None, end: date | None) -> str:
    if names & {"month", "month_short", "month_year"}:
        if not start or not end or (start.year, start.month) != (end.year, end.month):
            return "this file is for one month: choose a period within one month"
    if "period" in names and not (start and end):
        return "this file names its period: choose both days"
    return ""


def _period_words(
    start: date | None, end: date | None, date_format: str
) -> dict[str, str]:
    out: dict[str, str] = {}
    if start and end:
        out["period"] = f"{start.strftime(date_format)} - {end.strftime(date_format)}"
        month = _MONTHS[start.month - 1]
        out["month"] = f"{month} {start.year}"
        out["month_short"] = f"{month[:3]}, {start.year}"
        out["month_year"] = f"{start.month:02d}{start.year}"
    return out


def _filled(
    above: Sequence[Sequence[str]], values: Mapping[str, str], separator: str
) -> tuple[tuple[str, ...], ...]:
    """``above`` with each name replaced. A value that would split a line is
    refused; ``separator`` is that of a file whose receiver reads lines."""
    used = _asked_above(above)
    for name in used:
        value = values.get(name, "")
        if (
            not value.strip()
            or len(f"{value}.".splitlines()) > 1
            or (separator and separator in value)
        ):
            raise _CellRefused(f"the {name} cannot be written above the table")
    return tuple(
        tuple(_LINE_VALUE.sub(lambda found: values[found[1]], cell) for cell in line)
        for line in above
    )


@dataclass(frozen=True, slots=True)
class ExportPart:
    """Further data in the same file. A dataset with ``lines_of`` gives the
    lines of the file's own records; any other is read by its own filters."""

    dataset: Dataset
    layout: ExportLayout | None = None
    fields: Sequence[str] | None = None
    filters: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Join:
    """The related records some fields of a file come from."""

    name: str
    via: str
    target: Dataset
    columns: tuple[str, ...]


@dataclass(slots=True)
class _Section:
    """One part of a file, checked and ready to read."""

    dataset: Dataset
    layout: ExportLayout | None
    table: _Table
    #: The data object's fields and the related ones used.
    declared: Mapping[str, SourceColumn]
    currencies: Mapping[str, str]
    joins: tuple[_Join, ...]
    filters: dict[str, str]
    kind: FileKind | None
    #: Every field of the data the file draws on.
    used: tuple[str, ...]
    lines: bool = False
    query: DatasetQuery | None = None
    rows: list[Mapping[str, object]] = field(default_factory=list)


def snapshot_refusal(db: Session, tenant_id: UUID) -> str:
    """Why a file's rows may not be read in ``db``; empty when they may.

    The transaction is one snapshot, and on PostgreSQL it is scoped to
    ``tenant_id``: with no tenant every row is hidden and the file would be
    empty, and with another one it would hold that tenant's records."""
    connection = db.connection()
    if connection.get_isolation_level() not in ("REPEATABLE READ", "SERIALIZABLE"):
        return "the rows need a snapshot"
    if connection.dialect.name != "postgresql":
        return ""
    current = db.scalar(text("SELECT current_setting('app.current_tenant', true)"))
    if not current:
        return "no tenant is set for the snapshot"
    if str(current).lower() != str(tenant_id).lower():
        return "the snapshot is of another tenant"
    return ""


#: How a list takes its file: ``export_dataset`` behind the app's own gate.
#: ``(ctx, dataset, *, file_type, person_id, fields, filters, ids)``.
ExportRoad = Callable[..., ExportResult]


def kernel_export_road(
    ctx: ListContext, dataset: Dataset, **asked: Any
) -> ExportResult:
    """The file read in one read-only snapshot of the bound runtime."""
    from dotmac_kernel.session_runtime import resolve_database_runtime

    runtime = resolve_database_runtime()

    @contextmanager
    def snapshot() -> Iterator[Session]:
        with runtime.readonly_session() as db, runtime.tenant_scope(db, ctx.tenant_id):
            yield db

    # A list's context says who asks. A context that says nothing is the staff
    # one, which is all a declared list serves.
    asked.setdefault("audience", getattr(ctx, "audience", STAFF))
    return export_dataset(ctx, dataset, snapshot=snapshot, **asked)


@dataclass(frozen=True, slots=True)
class ExportPlan:
    """What a file would hold: its fields, those of its parts, and the row
    limit."""

    fields: tuple[str, ...]
    parts: tuple[tuple[str, ...], ...]
    row_limit: int


@dataclass(frozen=True, slots=True)
class ExportSeen:
    """What a file is about to hold, for the caller to compare."""

    fields: tuple[str, ...]
    row_count: int
    totals: tuple[tuple[str, str, Decimal], ...]


def check_dataset_export(
    ctx: ListContext,
    dataset: Dataset,
    *,
    file_type: str,
    person_id: UUID,
    audience: str,
    layout: ExportLayout | None = None,
    fields: Sequence[str] | None = None,
    filters: Mapping[str, str] | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    ids: Sequence[str] = (),
    parts: Sequence[ExportPart] = (),
) -> ExportPlan:
    """Every check of ``export_dataset`` that reads no record, for a file that
    is made later. A refusal leaves its audit line in ``ctx.db``."""
    made = _export(
        ctx,
        dataset,
        file_type=file_type,
        person_id=person_id,
        audience=audience,
        snapshot=None,
        layout=layout,
        fields=fields,
        filters=filters,
        period_start=period_start,
        period_end=period_end,
        ids=ids,
        parts=parts,
    )
    assert isinstance(made, ExportPlan)
    return made


@private_reads.gathered()
def export_dataset(
    ctx: ListContext,
    dataset: Dataset,
    *,
    file_type: str,
    person_id: UUID,
    audience: str,
    snapshot: Callable[[], AbstractContextManager[Session]],
    layout: ExportLayout | None = None,
    fields: Sequence[str] | None = None,
    filters: Mapping[str, str] | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    ids: Sequence[str] = (),
    parts: Sequence[ExportPart] = (),
    render: Callable[[Sequence[str], Sequence[Sequence[str]]], tuple[bytes, int]]
    | None = None,
    max_rows: int | None = None,
    expected: tuple[int, Sequence[tuple[str, str, Decimal]]] | None = None,
    expected_content_sha256: str = "",
    as_seen: Callable[[ExportSeen], bool] | None = None,
) -> ExportResult:
    """The file of a data object, or a refusal.

    ``layout`` is a stored layout; without one the file holds ``fields`` (every
    field the viewer may see, but no private one, when not named).
    ``person_id`` is who the
    reader is asked for, with the rights
    of ``ctx``, and ``audience`` what they ask as; anyone but staff gets a file
    only of data that lets them (``ShownTo.files``).
    ``snapshot`` yields a session scoped to the tenant in one
    REPEATABLE READ, read-only transaction. ``parts`` are further data in the
    same file (not a PDF). ``expected`` is the number of records
    and the totals (``ExportResult``) the person was shown, and
    ``expected_content_sha256`` the content (CSV and Excel only); if either
    differs now, there is no file. ``render`` and ``max_rows`` are for ``pdf``: the
    renderer gets the headings and the cells as text and returns the PDF and the
    number of rows it printed. ``ids`` are chosen records. ``as_seen`` is asked
    once the records are read and before any file: ``False`` refuses it.

    As with every export the audit line, for the file or the refusal, is in
    ``ctx.db``'s transaction: commit it."""
    made = _export(
        ctx,
        dataset,
        file_type=file_type,
        person_id=person_id,
        audience=audience,
        snapshot=snapshot,
        layout=layout,
        fields=fields,
        filters=filters,
        period_start=period_start,
        period_end=period_end,
        ids=ids,
        parts=parts,
        render=render,
        max_rows=max_rows,
        expected=expected,
        expected_content_sha256=expected_content_sha256,
        as_seen=as_seen,
    )
    assert isinstance(made, ExportResult)
    return made


def _export(
    ctx: ListContext,
    dataset: Dataset,
    *,
    file_type: str,
    person_id: UUID,
    audience: str,
    snapshot: Callable[[], AbstractContextManager[Session]] | None,
    layout: ExportLayout | None,
    fields: Sequence[str] | None,
    filters: Mapping[str, str] | None,
    period_start: date | None,
    period_end: date | None,
    ids: Sequence[str],
    parts: Sequence[ExportPart],
    render: Callable[[Sequence[str], Sequence[Sequence[str]]], tuple[bytes, int]]
    | None = None,
    max_rows: int | None = None,
    expected: tuple[int, Sequence[tuple[str, str, Decimal]]] | None = None,
    expected_content_sha256: str = "",
    as_seen: Callable[[ExportSeen], bool] | None = None,
) -> ExportResult | ExportPlan:
    """``export_dataset``; without a ``snapshot``, its checks only."""
    filters = dict(filters or {})
    declared = {item.name: item for item in dataset.filters}
    gate = _Gate(
        ctx,
        dataset.code,
        file_format=file_type if file_type in ("csv", "xlsx", "pdf") else "",
        # A typed text, a value that may hold private data and one that is
        # refused are recorded by their name only.
        filters={
            k: v
            if dataset.filter_audited(k) and not dataset.filter_refusal(k, v)
            else ""
            for k, v in filters.items()
            if k in declared
        },
        searched=any(
            declared[k].free_text and str(v).strip()
            for k, v in filters.items()
            if k in declared
        ),
        reason=layout.as_given_reason.strip() if layout else "",
    )
    if layout is not None:
        gate.layout, gate.layout_version = layout.code, layout.version
    ids = tuple(ids)
    gate.period = (period_start, period_end)
    gate.chosen = len(ids)
    refuse = gate.refuse
    # The person asks as what the context says they are.
    if getattr(ctx, "audience", audience) != audience:
        raise refuse("permission", ExportForbidden(dataset.code))
    if audience == STAFF:
        gate.require(dataset.permission, dataset.export_permission)
    else:
        # Only data that lets them take a file: their fields of their own
        # records, one part and no layout.
        said = next((s for s in dataset.shown_to if s.audience == audience), None)
        if said is None or not said.files or parts or layout is not None:
            raise refuse("permission", ExportForbidden(dataset.code))
        given = [c.name for c in dataset.columns if audience in c.to]
        if fields is None:
            fields = [n for n in given if dataset.allows(n, Use.FILE)]
        elif set(fields) - set(given):
            raise refuse("columns", ExportForbidden(dataset.code))
        gate.require(said.read)
    for part in parts:
        gate.require(part.dataset.permission, part.dataset.export_permission)
    if file_type not in ("csv", "xlsx", "pdf"):
        raise refuse("format", ExportRefused("the file type is csv, xlsx or pdf"))
    if file_type == "pdf" and parts:
        raise refuse("format", ExportRefused("a PDF holds one part"))
    if render is not None and expected_content_sha256:
        raise refuse("format", ExportRefused("a PDF's content is not compared"))
    if snapshot is not None and (file_type == "pdf") != (render is not None):
        raise refuse("format", ExportRefused("a PDF, and only a PDF, has a renderer"))
    if (period_start or period_end) and not dataset.dated:
        raise refuse("filter", ExportRefused("this data has no period"))
    if period_start and period_end and period_start > period_end:
        raise refuse("filter", ExportRefused("the period ends before it starts"))
    if ids and (dataset.key is None or len(set(ids)) != len(ids)):
        raise refuse("filter", ExportRefused("choose distinct records of this data"))

    main = _section(gate, ctx, dataset, layout, fields, filters, file_type)
    if main.kind is not None:
        gate.file_kind = main.kind.code
    gate.columns = main.used
    sections = [main]
    for part in parts:
        owner = part.dataset.lines_of
        if owner is not None and owner.dataset != dataset.code:
            error = ExportRefused("lines go only with the records they belong to")
            raise refuse("columns", error)
        if owner is None and (period_start or period_end) and not part.dataset.dated:
            raise refuse("filter", ExportRefused("a part of this file has no period"))
        section = _section(
            gate,
            ctx,
            part.dataset,
            part.layout,
            part.fields,
            dict(part.filters),
            file_type,
        )
        section.lines = owner is not None
        if (
            file_type == "csv"
            and section.layout
            and section.layout.delimiter != (layout.delimiter if layout else ",")
        ):
            raise refuse("format", ExportRefused("one separator in one file"))
        sections.append(section)
    export_rows = gate.limit()

    zone = gate.guard(lambda: load_display(ctx.db, ctx.tenant_id), lambda: 0)
    above: set[str] = set()
    for section in sections:
        if section.layout is None:
            continue
        if _over_exact(section.layout.above, section.table.exact):
            error = ExportRefused("nothing of the period stands over a key field")
            raise refuse("columns", error)
        above |= _asked_above(section.layout.above)
    why = _period_refusal(above, period_start, period_end)
    if why:
        raise refuse("filter", ExportRefused(why))
    if snapshot is None:
        return ExportPlan(main.used, tuple(s.used for s in sections[1:]), export_rows)
    organisation: list[str] = []

    viewer = Viewer(person_id, ctx.can, audience, db=ctx.db)
    for section in sections:
        data = section.dataset
        # The key is always read: a record given twice refuses the file.
        wanted = [name for name in section.used if "." not in name]
        wanted.append(data.key or "")
        wanted += [data.currencies[f] for f in wanted if f in data.currencies]
        wanted += [join.via for join in section.joins]
        if data.lines_of is not None and section.lines:
            wanted.append(data.lines_of.field)
        section.query = DatasetQuery(
            viewer,
            tuple(dict.fromkeys(wanted)),
            section.filters,
            None,
            _PAGE,
            None if section.lines else period_start,
            None if section.lines else period_end,
            ids if section is main else (),
            zone=zone.timezone,
            road=Use.FILE,
        )

    def read() -> None:
        scope = TenantScope(ctx.tenant_id)
        assert snapshot is not None
        with snapshot() as db:
            why = snapshot_refusal(db, ctx.tenant_id)
            if why:
                raise _CellRefused(why)
            if "organisation" in above:
                named = select(Tenant.name).where(Tenant.id == ctx.tenant_id)
                organisation.append(str(db.scalar(named) or ""))
            used = 0
            owners: tuple[str, ...] = ()
            for section in sections:
                query = section.query
                assert query is not None
                if section.lines:
                    # No owner is no line: an empty question asks for every one.
                    if not owners:
                        continue
                    query = replace(query, owners=owners)
                try:
                    section.rows = _read(
                        db, scope, section.dataset, query, export_rows - used
                    )
                except ExportTooLarge as exc:
                    raise ExportTooLarge(used + exc.count, export_rows) from None
                used += len(section.rows)
                if section.lines:
                    _own_lines(section, set(owners))
                _join(db, scope, section)
                if section is main and dataset.key:
                    owners = tuple(str(row[dataset.key]) for row in section.rows)

    with said_during() as left_out:
        gate.guard(read, lambda: 0)
    rows = main.rows
    count = len(rows)
    total = sum(len(section.rows) for section in sections)
    currencies: set[str] = set()
    totals: list[tuple[str, str, Decimal]] = []
    entries: list[Mapping[str, object]] = []
    for section in sections:
        prefix = "" if section is main else f"{section.dataset.code}:"
        currencies.update(_currencies(gate, section, total))
        totals += [(prefix + n, code, amount) for n, code, amount in _totals(section)]
        if section is not main:
            entry: dict[str, object] = {
                "data": section.dataset.code,
                "rows": len(section.rows),
                "columns": list(section.used),
                "filters": sorted(section.filters),
            }
            if section.layout is not None:
                entry["layout"] = section.layout.code
                entry["layout_version"] = section.layout.version
            entries.append(entry)
    gate.currencies = tuple(sorted(currencies))
    gate.totals = tuple(totals)
    gate.parts = tuple(entries)
    if expected is not None and (count, tuple(expected[1])) != (
        expected[0],
        gate.totals,
    ):
        error = ExportChanged(_STALE)
        raise refuse("changed", error, count)
    # Before the file and its line: a refused file never reads as "exported".
    if as_seen is not None:
        made_of = ExportSeen(gate.columns, count, gate.totals)
        if not gate.guard(lambda: as_seen(made_of), lambda: count):
            raise refuse("changed", ExportChanged(_STALE), count)

    if left_out:
        # A file says what it does not hold. Where its format has no room for a
        # line (a PDF's rows, a layout an outside party fixed), there is no file.
        if render is not None or main.kind is not None:
            raise refuse("content", ExportRefused(" ".join(left_out)), count)
        main.table = replace(main.table, first=tuple(left_out))

    def localise() -> None:
        # In place, so that the rows are held once; the reader's own are kept.
        for section in sections:
            for place, row in enumerate(section.rows):
                if any(isinstance(value, datetime) for value in row.values()):
                    section.rows[place] = {
                        name: value.astimezone(zone.timezone)
                        if isinstance(value, datetime)
                        else value
                        for name, value in row.items()
                    }

    gate.guard(localise, lambda: count)

    def cells(section: _Section) -> Iterator[list[object]]:
        return (
            _line(section.table, row, number)
            for number, row in enumerate(section.rows, 1)
        )

    moment = zone.datetime_format
    if render is not None:
        made = gate.guard(lambda: list(cells(main)), lambda: count)
        if max_rows is None:
            raise refuse("limit", ExportRefused("a PDF has a row limit of its own"))
        shown = [
            [str(safe_cell(_clean(_shown(value, moment)))) for value in line]
            for line in made
        ]
        name = _file_name(layout.filename if layout else "", dataset.code, "pdf")
        return _pdf(
            gate,
            lambda: render(tuple(main.table.headings), shown),
            row_count=count,
            max_rows=max_rows,
            export_rows=export_rows,
            filename=name,
            csv_available=True,
            digest=True,
        )

    def build() -> bytes:
        values = _period_words(period_start, period_end, zone.date_format)
        values["organisation"] = organisation[0] if organisation else ""
        written: list[_Written] = []
        for section in sections:
            made = section.layout
            if made is not None and _asked_above(made.above):
                separator = (
                    made.delimiter if section.kind and file_type == "csv" else ""
                )
                made = replace(made, above=_filled(made.above, values, separator))
            written.append(
                (
                    section.table,
                    made,
                    cells(section),
                    made is None or not made.as_given_reason.strip(),
                    export_rows,
                    moment,
                    section.kind is not None,
                )
            )
        if file_type == "xlsx":
            body = _book(written, [s.dataset.label for s in sections])
            bodies = [body] * len(sections)
        else:
            bodies = [_csv(*given) for given in written]
            body = b"\r\n".join(bodies)
        for number, (section, given) in enumerate(
            zip(sections, written, strict=True), 1
        ):
            _read_back(
                section.declared,
                section.table,
                given[1],
                file_type,
                bodies[number - 1],
                section.rows,
                given[3],
                moment,
                sheet=number,
            )
        return body

    body = gate.guard(build, lambda: count)
    gate.content_sha256 = _content_sha256(body, file_type, len(sections))
    if expected_content_sha256 and expected_content_sha256 != gate.content_sha256:
        raise refuse("changed", ExportChanged(_STALE), count)
    gate.file_sha256 = hashlib.sha256(body).hexdigest()
    name = _file_name(layout.filename if layout else "", dataset.code, file_type)
    return gate.release(body, name, _TYPES[file_type], count)


def _own_lines(section: _Section, owners: set[str]) -> None:
    assert section.dataset.lines_of is not None
    holds = section.dataset.lines_of.field
    if any(str(row[holds]) not in owners for row in section.rows):
        raise _CellRefused("a line of a record that is not in the file")


def _join(db: Session, scope: TenantScope, section: _Section) -> None:
    """The related fields, put on each row as ``<link>.<field>``."""
    assert section.query is not None
    for join in section.joins:
        key = join.target.key or ""
        ids = tuple(
            dict.fromkeys(
                str(row[join.via]) for row in section.rows if row[join.via] is not None
            )
        )
        columns = tuple(dict.fromkeys((key, *join.columns)))
        declared = {column.name: column for column in join.target.columns}
        found: dict[str, Mapping[str, object]] = {}
        for start in range(0, len(ids), _PAGE):
            query = DatasetQuery(
                section.query.viewer,
                columns,
                {},
                None,
                _PAGE,
                ids=ids[start : start + _PAGE],
                zone=section.query.zone,
                moment=section.query.moment,
                road=Use.FILE,
            )
            wanted = set(query.ids)
            after: str | None = None
            while True:
                page = join.target.reader.page(db, scope, replace(query, after=after))
                for row in page.rows:
                    if any(name not in row for name in columns):
                        raise _CellRefused("a row lacks a field that was asked for")
                    for name in columns:
                        why = value_refusal(declared[name], row[name])
                        if why:
                            raise _CellRefused(f"related field {name!r}: {why}")
                    record = str(row[key])
                    if record not in wanted:
                        raise _CellRefused("a related record not asked for, or twice")
                    wanted.discard(record)
                    found[record] = row
                if page.next is None:
                    break
                if page.next == after or not page.rows:
                    raise _CellRefused("the rows do not page forward")
                after = page.next
        for place, row in enumerate(section.rows):
            other = found.get(str(row[join.via]), {})
            section.rows[place] = {
                **row,
                **{f"{join.name}.{name}": other.get(name) for name in join.columns},
            }


def _related(
    ctx: ListContext, dataset: Dataset
) -> dict[str, tuple[RelatedColumns, Dataset, SourceColumn]]:
    """``<link>.<field>`` to its link, data and field, where this person may
    read AND export the related data."""
    if not dataset.related:
        return {}
    own = {column.name: column for column in dataset.columns}
    known = {item.code: item for item in installed_datasets()}
    found: dict[str, tuple[RelatedColumns, Dataset, SourceColumn]] = {}
    for link in dataset.related:
        target = known.get(link.dataset)
        if target is None or target.key is None:
            continue
        rights = (
            own[link.via].permission,
            target.permission,
            target.export_permission or "",
        )
        if not all(right is None or (right and ctx.can(right)) for right in rights):
            continue
        theirs = {column.name: column for column in target.columns}
        for name in link.columns:
            column = theirs.get(name)
            if column is None:
                continue
            label = f"{link.label} {column.label or name.replace('_', ' ')}"
            shown = replace(
                column, name=f"{link.name}.{name}", label=label, label_id=""
            )
            found[shown.name] = (link, target, shown)
    return found


def _in_file(
    dataset: Dataset,
    related: Mapping[str, tuple[RelatedColumns, Dataset, SourceColumn]],
    name: str,
) -> bool:
    """Whether the field, its own or a related one, is marked for files."""
    if name in related:
        _, target, _ = related[name]
        return target.allows(name.partition(".")[2], Use.FILE)
    return dataset.allows(name, Use.FILE)


def _section(
    gate: _Gate,
    ctx: ListContext,
    dataset: Dataset,
    layout: ExportLayout | None,
    fields: Sequence[str] | None,
    filters: dict[str, str],
    file_type: str,
) -> _Section:
    """One part's layout, filters and fields, with every right and the key field
    rule; else a refusal."""
    refuse = gate.refuse
    kind: FileKind | None = None
    feed: FileFeed | None = None
    if layout is not None and layout.data != dataset.code:
        for known, fed in installed_file_feeds():
            if (known.code, fed.dataset) == (layout.data, dataset.code):
                kind, feed = known, fed
        if kind is None:
            raise refuse("format", ExportRefused("the layout is for other data"))
    if layout is not None and layout.file_type != file_type:
        raise refuse("format", ExportRefused("the layout is for another file type"))
    if file_type == "pdf" and kind is not None:
        # Nothing could read the values back.
        raise refuse("format", ExportRefused("this data cannot be taken as a PDF"))
    by_name = {item.name for item in dataset.filters}
    for name, value in filters.items():
        if name not in by_name:
            error = ExportRefused(f"not a filter of this data: {name!r}")
            raise refuse("filter", error)
        gate.require(*dataset.filter_rights(name))
        why = dataset.filter_refusal(name, value)
        if why:
            raise refuse("filter", ExportRefused(why))

    declared = {column.name: column for column in dataset.columns}
    currencies = dict(dataset.currencies)
    related = _related(ctx, dataset)
    if layout is None:
        if fields is None:
            every = [*declared.items(), *((n, c[2]) for n, c in related.items())]
            fields = [
                name
                for name, column in every
                if not column.private
                and (column.permission is None or ctx.can(column.permission))
                and _in_file(dataset, related, name)
            ]
        offered = set(declared) | {
            f"{link.name}.{name}" for link in dataset.related for name in link.columns
        }
        if not fields or len(set(fields)) != len(fields) or set(fields) - offered:
            raise refuse(
                "columns", ExportRefused("choose distinct fields of this data")
            )
        # A related field this person may not read or export.
        if set(fields) - set(declared) - set(related):
            raise refuse("permission", ExportForbidden(dataset.code))
    elif fields is not None:
        raise refuse("columns", ExportRefused("the layout names the fields"))

    joins: dict[str, _Join] = {}
    for name in fields or ():
        if name in declared:
            continue
        link, target, shown = related[name]
        own = name.partition(".")[2]
        columns = [own]
        money = target.currencies.get(own)
        if money:
            said = next(c for c in target.columns if c.name == money)
            gate.require(*_rights(said.permission))
            columns.append(money)
            currencies[name] = f"{link.name}.{money}"
            declared.setdefault(f"{link.name}.{money}", said)
        declared[name] = shown
        held = joins.get(link.name)
        joins[link.name] = _Join(
            link.name,
            link.via,
            target,
            tuple(dict.fromkeys((*(held.columns if held else ()), *columns))),
        )

    if layout is None:
        columns_ = tuple(
            LayoutColumn(declared[n].label or n, (n,)) for n in fields or ()
        )
    else:
        columns_ = layout.columns
    exact: set[int] = set()
    if kind is not None and feed is not None:
        # The layout speaks of the kind's fields; here they become the object's.
        theirs = [name for column in columns_ for name in column.fields]
        if set(theirs) - set(feed.fields):
            raise refuse(
                "columns", ExportRefused("the layout uses a field of no such file")
            )
        why = _exact_refusal(columns_, kind.exact)
        if why:
            raise refuse("columns", ExportRefused(why))
        exact = _exact_places(columns_, kind.exact)
        if layout is not None and layout.file_type == "xlsx":
            why = _format_refusal(columns_, exact, kind.fields)
            if why:
                raise refuse("columns", ExportRefused(why))
        columns_ = tuple(_fed(c, feed) for c in columns_)
    used = tuple(dict.fromkeys(name for column in columns_ for name in column.fields))
    if set(used) - set(declared):
        raise refuse(
            "columns", ExportRefused("the layout uses a field this data does not have")
        )
    for name in used:
        gate.require(*_rights(declared[name].permission))
    # A named field or a saved layout never loses a column quietly: it refuses.
    for name in used:
        if not _in_file(dataset, related, name):
            error = ExportRefused(f"{name!r} is not marked for files")
            raise refuse("columns", error)
    # What is read to check or to link is held to the same mark.
    read = [currencies[name] for name in used if name in currencies]
    read += [join.via for join in joins.values()]
    if dataset.lines_of is not None:
        read.append(dataset.lines_of.field)
    for name in read:
        if "." not in name and name != dataset.key:
            if not dataset.allows(name, Use.FILE):
                why = f"{name!r} is read for this file and is not marked for files"
                raise refuse("columns", ExportRefused(why))
    for join in joins.values():
        for name in join.columns:
            if name != join.target.key and not join.target.allows(name, Use.FILE):
                why = f"'{join.name}.{name}' is not marked for files"
                raise refuse("columns", ExportRefused(why))
    return _Section(
        dataset,
        layout,
        _shaped(declared, columns_, exact),
        declared,
        currencies,
        tuple(joins.values()),
        filters,
        kind,
        used,
    )


@dataclass(frozen=True, slots=True)
class LayoutPreview:
    body: bytes
    #: The same file as lines of text, read back from the bytes.
    lines: tuple[tuple[str, ...], ...]


def preview_layout(
    db: Session,
    tenant_id: UUID,
    layout: ExportLayout,
    fields: Sequence[SourceColumn],
    *,
    exact: Sequence[str] = (),
) -> LayoutPreview:
    """``layout`` written from the made-up examples of ``fields``, one line.

    No record is read, so no right is asked and nothing is audited. ``fields``
    are the data object's, or a file kind's with its ``exact`` ones."""
    declared = {column.name: column for column in fields}
    used = {name for column in layout.columns for name in column.fields}
    if used - set(declared):
        raise ExportRefused("the layout uses a field this data does not have")
    why = _exact_refusal(layout.columns, exact)
    places = set() if why else _exact_places(layout.columns, exact)
    if not why and layout.file_type == "xlsx":
        why = _format_refusal(layout.columns, places, fields)
    if why:
        raise ExportRefused(why)
    table = _shaped(declared, layout.columns, places)
    zone = load_display(db, tenant_id)
    row = {
        name: value.astimezone(zone.timezone) if isinstance(value, datetime) else value
        for name, value in ((c.name, c.example) for c in fields)
    }
    protect = not layout.as_given_reason.strip()
    moment = zone.datetime_format
    if _over_exact(layout.above, places):
        raise ExportRefused("nothing of the period stands over a key field")
    # Made-up: an organisation and a month.
    values = _period_words(date(2026, 1, 1), date(2026, 1, 31), zone.date_format)
    values["organisation"] = "Example Organisation"
    try:
        separator = layout.delimiter if exact and layout.file_type == "csv" else ""
        layout = replace(layout, above=_filled(layout.above, values, separator))
        lines = [_line(table, row, 1)]
        given = (table, layout, lines, protect, 1, moment, bool(exact))
        body = (
            _book([given], ["Export"]) if layout.file_type == "xlsx" else _csv(*given)
        )
        _read_back(
            declared, table, layout, layout.file_type, body, [row], protect, moment
        )
    except (TabularRefused, _CellRefused) as exc:
        raise ExportRefused(str(exc)) from None
    lines = _parsed(body, layout.file_type, layout.delimiter)
    return LayoutPreview(body, tuple(tuple(line) for line in lines))


def _rights(*permissions: str | None) -> tuple[str, ...]:
    return tuple(p for p in permissions if p is not None)


def _exact_refusal(columns: Sequence[LayoutColumn], exact: Sequence[str]) -> str:
    """Why the fields carried exactly do not each stand once, alone."""
    named = [name for column in columns for name in column.fields]
    for name in exact:
        alone = [c for c in columns if c.fields == (name,)]
        if named.count(name) != 1 or len(alone) != 1:
            return f"{name!r} stands exactly once, alone in its column"
    return ""


def _exact_places(columns: Sequence[LayoutColumn], exact: Sequence[str]) -> set[int]:
    return {
        place
        for place, c in enumerate(columns)
        if len(c.fields) == 1 and c.fields[0] in exact
    }


def _shaped(
    declared: Mapping[str, SourceColumn],
    columns: tuple[LayoutColumn, ...],
    exact: set[int],
) -> _Table:
    words = (ColumnType.CHOICE, ColumnType.BOOLEAN)
    kinds = [
        (c.type or ColumnType.TEXT)
        if c.cell is not None
        else ColumnType.TEXT
        if declared[c.fields[0]].type in words
        else declared[c.fields[0]].type
        for c in columns
    ]
    sources = [declared[c.fields[0]] if c.cell is None else None for c in columns]
    return _Table([c.heading for c in columns], columns, kinds, sources, exact)


def _shows_all(code: str, kind: ColumnType) -> bool:
    """Whether the Excel number format ``code`` hides nothing of a ``kind``."""
    if kind not in (ColumnType.DATE, ColumnType.DATETIME):
        # A red second section repeats the first; a negative value, whose sign
        # it would drop, is refused when the file is read back.
        first, _, second = code.partition(";")
        if second == f"[Red]{first}":
            code = first
        return _WHOLE_NUMBER.fullmatch(code) is not None
    code = code.removesuffix(";@")  # text in a date cell stays as it is
    if kind == ColumnType.DATETIME:
        if not code.endswith(_CLOCK):
            return False
        code = code.removesuffix(_CLOCK)
    elif code == "@":
        return True
    found = _WHOLE_DATE.fullmatch(code)
    return found is not None and {p[0] for p in found.group(1, 3, 4)} == set("dmy")


def _format_refusal(
    columns: Sequence[LayoutColumn], exact: set[int], fields: Sequence[SourceColumn]
) -> str:
    """Why an exact column's Excel format would hide part of its value."""
    types = {c.name: c.type for c in fields}
    for place in sorted(exact):
        code = columns[place].number_format
        if code and not _shows_all(code, types[columns[place].fields[0]]):
            return f"column {place + 1}: the format does not show the whole value"
    return ""


def _fed(column: LayoutColumn, feed: FileFeed) -> LayoutColumn:
    """A kind's column, reading the object's own fields."""
    own = tuple(feed.fields[name] for name in column.fields)
    if column.cell is None:
        return replace(column, fields=own)
    rule, named = column.cell, tuple(zip(column.fields, own, strict=True))
    return replace(
        column,
        fields=own,
        cell=lambda row, number: rule(
            {name: row[theirs] for name, theirs in named}, number
        ),
    )


def _currencies(gate: _Gate, section: _Section, count: int) -> set[str]:
    """The currencies of the amounts in this part. An amount whose currency
    column is not in the file is taken only if all such are of one currency."""
    shown = {c.fields[0] for c in section.table.columns if c.cell is None}
    every: set[str] = set()
    unmarked: set[str] = set()
    for money, currency in section.currencies.items():
        if money not in section.used:
            continue
        found = {
            str(row[currency] or "") for row in section.rows if row[money] is not None
        }
        every |= found
        if currency not in shown:
            unmarked |= found
    if len(unmarked) > 1:
        error = ExportRefused(
            "amounts of more than one currency, and no column that says which"
        )
        raise gate.refuse("content", error, count)
    return every - {""}


def _totals(section: _Section) -> list[tuple[str, str, Decimal]]:
    """Each amount of this part summed by currency: (field, currency, total)."""
    sums: dict[tuple[str, str], Decimal] = {}
    for name in section.used:
        if section.declared[name].type != ColumnType.MONEY:
            continue
        currency = section.currencies.get(name)
        for row in section.rows:
            if row[name] is not None:
                key = (name, str(row[currency] or "") if currency else "")
                sums[key] = sums.get(key, Decimal(0)) + Decimal(str(row[name]))
    return [(name, code, total) for (name, code), total in sorted(sums.items())]


def _read(
    db: Session,
    scope: TenantScope,
    dataset: Dataset,
    query: DatasetQuery,
    limit: int,
) -> list[Mapping[str, object]]:
    """Every row the data object counts, and every chosen record; else refused."""
    count = dataset.reader.count(db, scope, query)
    if count > limit:
        raise ExportTooLarge(count, limit)
    if count < len(query.ids):
        raise _CellRefused(
            f"{len(query.ids) - count} of {len(query.ids)} chosen records "
            "can no longer be shown"
        )
    found: list[Mapping[str, object]] = []
    declared = {column.name: column for column in dataset.columns}
    seen: set[str] = set()
    chosen = set(query.ids)
    after: str | None = None
    while True:
        page = dataset.reader.page(db, scope, replace(query, after=after))
        for row in page.rows:
            if any(name not in row for name in query.columns):
                raise _CellRefused("a row lacks a field that was asked for")
            for name in query.columns:
                why = value_refusal(declared[name], row[name])
                if why:
                    raise _CellRefused(f"row {len(found) + 1}, field {name!r}: {why}")
            key = str(row[dataset.key or ""])
            if row[dataset.key or ""] is None or key in seen:
                raise _CellRefused(
                    f"row {len(found) + 1}: a record with no key or given twice"
                )
            seen.add(key)
            if query.ids:
                if key not in chosen:
                    raise _CellRefused("a record was given that was not chosen")
                chosen.discard(key)
            found.append(row)
        if len(found) > count:
            break
        if page.next is None:
            break
        if page.next == after or not page.rows:
            raise _CellRefused("the rows do not page forward")
        after = page.next
    if len(found) != count:
        raise ExportChanged()
    return found


def _line(table: _Table, row: Mapping[str, object], number: int) -> list[object]:
    out: list[object] = []
    for column, source in zip(table.columns, table.sources, strict=True):
        if column.cell is not None:
            out.append(column.cell({f: row[f] for f in column.fields}, number))
        elif source is not None:
            out.append(shown_word(source, row[column.fields[0]]))
        else:
            raise _CellRefused("a column has neither a rule nor a field")
    return out


def _shown(value: object, moment: str) -> str:
    """A cell as text. A moment is already in the app's time zone."""
    if isinstance(value, datetime):
        return value.strftime(moment)
    if isinstance(value, date):
        return value.isoformat()
    return _fixed_text(value, True)


def _clean(text: str) -> str:
    """``text`` without the tabs and control characters that would refuse a
    file; line breaks stay."""
    return _UNCLEAN.sub(" ", text.replace("\r\n", "\n"))


#: One part as the writers take it: table, layout, lines, formula protection,
#: row limit, how a moment is written, and whether a value Excel cannot hold
#: refuses the file.
type _Written = tuple[
    _Table, ExportLayout | None, Iterable[Sequence[object]], bool, int, str, bool
]


def _converted(
    table: _Table,
    layout: ExportLayout | None,
    file_type: str,
    lines: Iterable[Sequence[object]],
    protect: bool,
    moment: str,
    strict: bool,
) -> tuple[int, Iterator[list[object]]]:
    """The number of lines before the data, and every line as a writer takes it.

    ``strict``: a value Excel cannot hold refuses the file; else it is text."""
    from dotmac_kernel.tabular import fixed_cell_value

    top: list[list[object]] = [[sentence] for sentence in table.first]
    if layout is not None:
        top += [list(line) for line in layout.above]
    if layout is None or layout.heading:
        top.append(list(table.headings))
    width = len(table.columns)
    if any(len(line) > width for line in top):
        raise _CellRefused("a line above is wider than the file")
    top = [line + [None] * (width - len(line)) for line in top]

    def one(value: object, kind: ColumnType, where: str) -> object:
        """A number or a date where its column writes one; else text."""
        if value is None:
            return None

        def excel(cell: object) -> bool:
            """Whether Excel holds it as a number or date; else it is text."""
            if file_type != "xlsx":
                return False
            try:
                return fixed_cell_value(cell, kind)
            except ValueError:
                if strict:
                    raise
                return False

        try:
            if isinstance(value, datetime):
                if kind is ColumnType.DATETIME:
                    local = value.replace(tzinfo=None)
                    if excel(local):
                        return local
                value = value.strftime(moment)
            elif isinstance(value, date) and kind is not ColumnType.DATE:
                value = value.isoformat()
            if excel(value):
                return value
            if isinstance(value, date):
                # CSV takes the date as it is; Excel text when it cannot hold it.
                return value if file_type == "csv" else value.isoformat()
            if isinstance(value, str) and protect:
                value = str(safe_cell(_clean(value)))
            return _fixed_text(value, True)
        except ValueError as exc:
            # Where, never what: the value may be private.
            raise _CellRefused(f"{where}: {exc}") from None

    def kept(value: object, where: str) -> object:
        if value in (None, ""):
            return None
        if file_type != "csv" or not _DIGITS.fullmatch(str(value)):
            raise _CellRefused(f"{where}: only digits can be kept by Excel")
        return f'="{value}"'

    # A red section without a sign would show -5 as 5, in any column.
    red = {
        place
        for place, column in enumerate(table.columns, 1)
        if file_type == "xlsx" and ";[Red]" in (column.number_format or "")
    }

    def converted() -> Iterator[list[object]]:
        # A row at a time, while the file is written. A value that cannot be
        # written raises through the writer, so no file is handed out.
        for number, line in enumerate(top, 1):
            yield [
                one(v, ColumnType.TEXT, f"line {number}, column {place}")
                for place, v in enumerate(line, 1)
            ]
        for number, line in enumerate(lines, 1):
            for place in red:
                value = line[place - 1]
                if isinstance(value, int | float | Decimal) and value < 0:
                    raise _CellRefused(
                        f"row {number}, column {place}: "
                        "A negative amount can't stand in this format."
                    )
            yield [
                kept(v, f"row {number}, column {place}")
                if table.columns[place - 1].kept_by_excel
                else one(v, kind, f"row {number}, column {place}")
                for place, (v, kind) in enumerate(
                    zip(line, table.kinds, strict=True), 1
                )
            ]

    return len(top), converted()


def _book(written: Sequence[_Written], labels: Sequence[str]) -> bytes:
    """A workbook, one sheet for each part."""
    from dotmac_kernel.tabular import fixed_book, fixed_sheet

    sheets = []
    allowed = 0
    for given, label in zip(written, labels, strict=True):
        table, layout, lines, protect, limit, moment, strict = given
        head, converted = _converted(
            table, layout, "xlsx", lines, protect, moment, strict
        )
        # One limit for the data of all sheets, and each sheet's lines above.
        allowed += head + (0 if sheets else limit)
        alone = "Export" if len(written) == 1 else label
        sheets.append(
            fixed_sheet(
                table.kinds,
                converted,
                [c.number_format for c in table.columns],
                name=layout.sheet_name if layout else alone,
                column_widths=[c.width for c in table.columns],
                head_rows=head,
                widen=strict,
            )
        )
    return fixed_book(sheets, row_limit=allowed)


def _csv(
    table: _Table,
    layout: ExportLayout | None,
    lines: Iterable[Sequence[object]],
    protect: bool,
    limit: int,
    moment: str,
    strict: bool,
) -> bytes:
    out = io.BytesIO()
    target = io.TextIOWrapper(out, encoding="utf-8", newline="")
    writer = csv.writer(
        target,
        delimiter=layout.delimiter if layout else ",",
        lineterminator="\r\n",
    )
    _, converted = _converted(table, layout, "csv", lines, protect, moment, strict)
    for line in converted:
        writer.writerow([_shown(value, moment) for value in line])
    target.flush()
    return out.getvalue()


def _content_sha256(body: bytes, file_type: str, sheets: int = 1) -> str:
    """A CSV as it is; of a workbook the sheets, cells in their places."""
    if file_type == "xlsx":
        with zipfile.ZipFile(io.BytesIO(body)) as book:
            body = b"".join(
                book.read(f"xl/worksheets/sheet{number}.xml")
                for number in range(1, sheets + 1)
            )
    return hashlib.sha256(body).hexdigest()


def _parsed(
    body: bytes, file_type: str, delimiter: str, sheet: int = 1
) -> Iterator[list[str]]:
    """The file's lines as text, one at a time, read from the bytes that will be
    handed out."""
    if file_type == "csv":
        source = io.TextIOWrapper(io.BytesIO(body), encoding="utf-8", newline="")
        yield from csv.reader(source, delimiter=delimiter)
        return
    with (
        zipfile.ZipFile(io.BytesIO(body)) as book,
        book.open(f"xl/worksheets/sheet{sheet}.xml") as part,
    ):
        data: ElementTree.Element | None = None
        for event, element in ElementTree.iterparse(  # noqa: S314
            part, events=("start", "end")
        ):
            if event == "start":
                if element.tag == f"{_SHEET}sheetData":
                    data = element
                continue
            if element.tag != f"{_SHEET}row":
                continue
            cells = []
            for cell in element.findall(f"{_SHEET}c"):
                inline = cell.find(f"{_SHEET}is/{_SHEET}t")
                value = cell.find(f"{_SHEET}v")
                if inline is not None:
                    text = inline.text or ""
                    cells.append(text.replace("_x005F_", "_"))
                else:
                    cells.append(value.text or "" if value is not None else "")
            yield cells
            # Dropped once read, so that the sheet is never held whole.
            element.clear()
            if data is not None:
                data.clear()


def _says(
    text: str, value: object, kind: ColumnType, file_type: str, moment: str
) -> bool:
    """Whether a cell of the file says what the data object said. Text may only
    have leading zeros added; a number is the same number."""
    if value is None or value == "":
        return text == ""
    if kind in _NUMBERS:
        try:
            return Decimal(text) == Decimal(str(value))
        except InvalidOperation:
            return False
    if isinstance(value, datetime):
        if file_type == "xlsx" and kind is ColumnType.DATETIME:
            serial = (value.replace(tzinfo=None) - _EXCEL_DAY) / timedelta(days=1)
            # A moment Excel cannot hold is written as text.
            early = value.date() < _FIRST_DATE
            return text == (value.strftime(moment) if early else repr(serial))
        return text == value.strftime(moment)
    if isinstance(value, date):
        if file_type == "xlsx":
            return text in (str((value - _EPOCH).days), value.isoformat())
        return text == value.isoformat()
    own = str(value)
    return text == own or (bool(own) and text == own.zfill(len(text)))


def _read_back(
    declared: Mapping[str, SourceColumn],
    table: _Table,
    layout: ExportLayout | None,
    file_type: str,
    body: bytes,
    rows: Sequence[Mapping[str, object]],
    protect: bool,
    moment: str,
    *,
    sheet: int = 1,
) -> None:
    delimiter = layout.delimiter if layout else ","
    above = len(table.first) + (len(layout.above) if layout else 0)
    above += 1 if layout is None or layout.heading else 0
    # Every column that is simply its field, and every exact one.
    checked = [
        (place, column.fields[0] if column.fields else "")
        for place, column in enumerate(table.columns)
        if table.sources[place] is not None
        or place in table.exact
        or column.kept_by_excel
    ]

    def check(number: int, line: Sequence[str], row: Mapping[str, object]) -> None:
        for place, name in checked:
            text = line[place] if place < len(line) else ""
            if table.columns[place].kept_by_excel:
                source = table.sources[place]
                if source is None:
                    kept = _KEPT.fullmatch(text) is not None
                else:
                    held = shown_word(source, row[name])
                    kept = text == ("" if held in (None, "") else f'="{held}"')
                if not kept:
                    raise _CellRefused(
                        f"row {number}, column {place + 1}: not what the data holds"
                    )
                continue
            column = declared[name]
            if place in table.exact and column.type in _NUMBERS and text:
                if not _AMOUNT.fullmatch(text):
                    raise _CellRefused(
                        f"row {number}, column {place + 1}: not what the data holds"
                    )
                code = table.columns[place].number_format or ""
                shown = len(code.partition(";")[0].partition(".")[2])
                if (
                    file_type == "xlsx"
                    and table.kinds[place] in _NUMBERS
                    and code not in ("", "@")
                    and len(text.partition(".")[2].rstrip("0")) > shown
                ):
                    raise _CellRefused(
                        f"row {number}, column {place + 1}: the format hides decimals"
                    )
            value = row[name]
            if table.sources[place] is not None:
                value = shown_word(column, value)
            if isinstance(value, str) and protect and place not in table.exact:
                value = str(safe_cell(_clean(value)))
            if isinstance(value, str):
                value, text = value.replace("\r\n", "\n"), text.replace("\r\n", "\n")
            if not _says(text, value, column.type, file_type, moment):
                # Where, never what: the value may be private.
                raise _CellRefused(
                    f"row {number}, column {place + 1}: not what the data holds"
                )

    wrong: _CellRefused | None = None
    lines = 0
    for line in _parsed(body, file_type, delimiter, sheet):
        lines += 1
        number = lines - above
        if wrong is None and 0 < number <= len(rows):
            try:
                check(number, line, rows[number - 1])
            except _CellRefused as exc:
                # Kept until every line is counted.
                wrong = exc
    if lines != above + len(rows):
        raise _CellRefused("the file does not hold the rows of the data")
    if wrong is not None:
        raise wrong


__all__ = [
    "LINE_VALUES",
    "ExportLayout",
    "ExportPart",
    "ExportPlan",
    "ExportSeen",
    "LayoutColumn",
    "LayoutPreview",
    "check_dataset_export",
    "export_dataset",
    "line_values",
    "preview_layout",
    "snapshot_refusal",
]
