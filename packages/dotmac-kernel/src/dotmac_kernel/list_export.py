"""The safe export road: one file, the screen's own rows, nothing cut short.

``export_list`` writes a declared list as CSV or Excel. A file the app has
prepared itself goes through ``export_workbook`` (one or several sheets) or
``export_csv_sections`` (several tables); ``export_fixed_file`` writes a file
whose layout an outside party fixed. All four go through one gate: the right,
the row limit (counted here as the rows are written, never taken from the
caller) and an audit entry, for a file and for a refusal. A file that cannot be
finished is not returned at all.

``export_rendered_file`` puts a PDF the app renders itself through the same
gate. The gate cannot count the rows inside a PDF, so there the caller states
them, and they are checked before anything is rendered.

``dotmac_kernel.tabular`` is the low-level
writer beneath; a route does not call it.

Data leaves the app in ONE file, so an export is a decision of its own:

* **Its own permission** (``ListSpec.export_permission``); the read permission is
  not enough, and a list with none cannot be exported.
* **Same reader as the screen**: the current filters and sort, through
  ``ListReader.rows``; only the visible, exportable columns, and a column the
  viewer may not see never leaves (the effective columns already exclude it).
* **Read permission too, and column permissions again**: the list's read
  permission is required as well as the export one, and a column whose
  permission the context lacks is never written, whatever was passed in.
* **Audited before the file leaves**: the gate writes the entry itself (the
  caller cannot replace it), in the caller's session, before the file is
  returned; if it cannot be written there is no file. A refusal is audited too,
  with its reason, so the caller must commit after a refusal as well. The entry
  holds the person, list, columns, filters and row count; the search text itself
  and undeclared filters are never written (they can hold personal data).
* **No-store**, an attachment, and ``nosniff``.
* **Formula-safe** (every file but the fixed one): a cell that begins like a
  formula is made inert; numbers stay numbers, also when they arrive as text, and
  a lone ``-`` stays as it is.
* **Refused above the limit** (``lists/export_row_limit``) and never cut short:
  the count is checked first, and the rows are read one past the limit so a list
  that grew in between is refused too.

Functions over a reader: no response object.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, Final, Literal, TypeVar
from uuid import UUID

from dotmac_kernel import private_reads
from dotmac_kernel.lists import (
    EXPORT_ROW_LIMIT,
    FilterSpec,
    ListContext,
    ListSpec,
    filter_options,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from dotmac_kernel.datasets import ColumnType
    from dotmac_kernel.tabular import CsvSection, Sheet
    from dotmac_kernel.wording import ColumnCatalogueSpec, EffectiveColumns

#: A cell starting with one of these is read as a formula.
_FORMULA_START: Final = (
    *("=", "+", "-", "@", "\t", "\r", "\n"),
    *("\uff1d", "\uff0b", "\uff0d", "\uff20"),  # the full-width forms of the signs
)
#: What no cell keeps: controls other than tab and the line ends, and what is
#: not a character at all.
_DROPPED: Final = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]"
)
#: Spaces of every kind and invisible marks: a reader may skip them before the
#: formula sign, so they are looked through (and kept).
_UNSEEN: Final = frozenset({"Zs", "Zl", "Zp", "Cf"})
#: Characters of other kinds that show as nothing: variation selectors, the
#: combining grapheme joiner, the Hangul fillers and the blank braille pattern.
_BLANK: Final = frozenset(
    map(
        chr,
        (
            *(0x034F, 0x115F, 0x1160, 0x180B, 0x180C, 0x180D, 0x180F),
            *(0x2800, 0x3164, 0xFFA0),
            *range(0xFE00, 0xFE10),
            *range(0xE0100, 0xE01F0),
        ),
    )
)
#: What a program reads as "not a number" or as infinity.
_NOT_FINITE: Final = re.compile(
    r"\s*[+-]?(s?nan|inf|infinity)\s*", re.IGNORECASE | re.ASCII
)
#: Text that is nothing but a signed number, with or without thousands commas,
#: decimals and a percent sign. It cannot call anything.
_PLAIN_NUMBER: Final = re.compile(r"[+-]?([0-9]{1,3}(,[0-9]{3})+|[0-9]+)(\.[0-9]+)?%?")
#: A phone number written with spaces: a plus sign, then only digits and single
#: spaces, ending in a digit. No formula made of these does anything.
_SPACED_PHONE: Final = re.compile(r"\+(?: ?[0-9])+")
#: What the browser is told. No cache, an attachment, never sniffed.
EXPORT_HEADERS: Final[Mapping[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Content-Type": "text/csv; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
}
_FILENAME = re.compile(r"[^a-z0-9._-]")
#: What a fixed file refuses in a cell: controls, anything a reader takes for a
#: new line, a byte-order mark, and unpaired surrogates.
_FIXED_REFUSED: Final = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufeff\ud800-\udfff]"
)
#: The audit action of every export and refused export.
EXPORT_ACTION: Final = "list.export"
#: What a person is told when the app's own code failed: never its words, which
#: can hold a value from a row.
_UNWRITABLE: Final = "the rows could not be written"
_log: Final = logging.getLogger(__name__)
_T = TypeVar("_T")


class ExportRefused(Exception):
    """Base for a refused export; nothing was written."""


class ExportForbidden(ExportRefused):
    """No export permission, or the list cannot be exported."""


class ExportLimitUnknown(ExportRefused):
    """No usable row limit, so nothing is exported."""


class ExportTooLarge(ExportRefused):
    """More rows than the limit: narrow the filter."""

    def __init__(self, count: int, limit: int) -> None:
        super().__init__(f"{count} rows exceeds the export limit of {limit}")
        self.count = count
        self.limit = limit


class ExportPdfTooLarge(ExportTooLarge):
    """More rows than one PDF may hold. The words name the CSV only when the
    caller says there is one and it would take that many rows."""

    def __init__(self, count: int, limit: int, *, csv: bool) -> None:
        advice = (
            "narrow the filter, or export it as CSV" if csv else "narrow the filter"
        )
        ExportRefused.__init__(
            self, f"{count} rows exceeds the PDF limit of {limit}; {advice}"
        )
        self.count = count
        self.limit = limit
        self.csv = csv


class ExportChanged(ExportRefused):
    """The records are not those counted or shown, so there is no file."""

    def __init__(
        self, why: str = "the records changed while exporting; try again"
    ) -> None:
        super().__init__(why)


class _CellRefused(ValueError):
    """The gate's own words about a row: where it fails, never what it holds."""


@dataclass(frozen=True, slots=True)
class ShortLine:
    """A line of a fixed layout that has fewer columns on purpose: a title, or
    ``ShortLine()`` for a blank line. Its cells are checked like any others. A
    text file writes them and nothing more; a workbook leaves the rest empty."""

    cells: Sequence[object] = ()

    def __post_init__(self) -> None:
        if isinstance(self.cells, str | bytes):
            raise TypeError("a short line takes a list of cells, not one word")
        object.__setattr__(self, "cells", tuple(self.cells))


@dataclass(frozen=True, slots=True)
class ExportJob:
    """A scheduled job as the one who exports: the ``actor`` of its context.
    It must be the job the runner claimed, outside any web request; a person's
    own export names that person."""

    name: str

    def __post_init__(self) -> None:
        name = self.name
        if not (
            isinstance(name, str)
            and 0 < len(name) <= 120
            and name == name.strip()
            and name.isprintable()
        ):
            raise ValueError("an export job has a plain name of 1 to 120 characters")


def _running_job(db: Session, name: str) -> str:
    """``name``, when it really is the job now running."""
    from dotmac_kernel.audit import MissingAuditActorError
    from dotmac_kernel.audit_record import claimed_job, names_a_person
    from dotmac_kernel.logging import request_id_var
    from dotmac_kernel.request_evidence import UNSET_EVIDENCE, current_evidence

    if current_evidence() is not UNSET_EVIDENCE or request_id_var.get():
        raise MissingAuditActorError("a web request cannot export as a job")
    if names_a_person(db):
        raise MissingAuditActorError("a person's session cannot export as a job")
    if claimed_job() != name:
        raise MissingAuditActorError("an export job names the job that is running")
    return name


@dataclass(frozen=True, slots=True)
class ExportAudit:
    """What the audit entry records. Never the search text."""

    #: The signed-in account (``ListContext.actor_id``).
    actor_id: str
    list_code: str
    columns: tuple[str, ...]
    filters: Mapping[str, str]
    #: That free text was used; the text itself is never audited.
    searched: bool
    row_count: int
    #: ``csv``, ``xlsx``, ``fixed`` or ``pdf``.
    file_format: str = "csv"
    #: Empty for a file; else why there is none: ``permission``, ``format``,
    #: ``filter``, ``columns``, ``limit``, ``changed``, ``content``, ``reason`` or
    #: ``failed`` (the app's renderer raised).
    #: A stored layout refused before the data is read: ``layout`` (none
    #: published under that code) or ``unconfirmed``.
    #: A web route
    #: that refuses before the list is read uses ``unavailable`` or ``query``.
    refused: str = ""
    #: Why a fixed file may skip formula protection (``export_fixed_file``).
    reason: str = ""
    #: The stored layout and version a data object's file was made with.
    layout: str = ""
    layout_version: int | None = None
    #: The file kind that layout is for, if it is for one.
    file_kind: str = ""
    #: SHA-256 of a data object's file (``export_dataset``).
    #: A scheduled job took the file (:class:`ExportJob`), not a person.
    job: str = ""
    file_sha256: str = ""
    #: A data object's export: the period asked (ISO days), how many records
    #: were chosen, and the currencies of its amounts.
    period_start: str = ""
    period_end: str = ""
    chosen: int = 0
    currencies: tuple[str, ...] = ()
    #: The further parts of a data object's file: data, rows, columns, names of
    #: filters and layout of each.
    parts: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class ExportResult:
    body: bytes
    filename: str
    headers: Mapping[str, str]
    row_count: int
    layout: str = ""
    layout_version: int | None = None
    file_sha256: str = ""
    currencies: tuple[str, ...] = ()
    #: SHA-256 of what a data object's sheet or CSV holds: the same content
    #: gives the same value, where a workbook's bytes carry the time.
    content_sha256: str = ""
    #: Each amount of a data object's file by currency: (field, currency, sum).
    totals: tuple[tuple[str, str, Decimal], ...] = ()
    #: The fields a data object's file holds, and its further parts.
    fields: tuple[str, ...] = ()
    parts: tuple[Mapping[str, object], ...] = ()


def is_plain_number(text: str) -> bool:
    """Text that is only a signed number; ``safe_cell`` keeps it."""
    return _PLAIN_NUMBER.fullmatch(text) is not None


def safe_cell(value: object) -> object:
    """A cell value that cannot run as a formula. Numbers stay numbers.

    Control characters are removed. Text that then begins like a formula, also
    behind spaces, apostrophes or invisible marks, gets a leading apostrophe.
    Text that is entirely a plain signed number, a lone ``-``, or a plus sign
    followed by digits and single spaces (a phone number) is kept. A
    string enum is written as its value."""
    if isinstance(value, Enum) and isinstance(value.value, str):
        value = value.value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float | Decimal):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    text = _DROPPED.sub("", str(value))
    if text == "-" or is_plain_number(text) or _SPACED_PHONE.fullmatch(text):
        return text
    start = next(
        (
            i
            for i, c in enumerate(text)
            if c != "'" and c not in _BLANK and unicodedata.category(c) not in _UNSEEN
        ),
        len(text),
    )
    if text.startswith(_FORMULA_START, start):
        return "'" + text
    return text


def original_cell(text: str) -> str:
    """The text ``safe_cell`` marked, without its mark; any other text as it is.

    A spaced phone number is no longer marked, but files written before, and an
    app's own writer, do mark it, so one apostrophe before such a number is taken
    off too. Starter's writer never marked a number without spaces, so that one
    keeps it. New files stay exact: a typed apostrophe is written as two.

    Exact for a cell that went through ``safe_cell``, so for lists and their
    Excel files. Not for a fixed layout (``export_fixed_file``,
    ``export_fixed_workbook``) or a file from elsewhere: there the apostrophe is
    text. The caller must know which it has."""
    if not text.startswith("'"):
        return text
    rest = text[1:]
    # Starter's writer never marked a number without spaces: there it is text.
    spaced = _SPACED_PHONE.fullmatch(rest) is not None and not is_plain_number(rest)
    return rest if spaced or safe_cell(rest) == text else text


def record_export(db: Session, tenant_id: UUID, entry: ExportAudit) -> None:
    """One audit line for an export or a refused export, in ``db``'s transaction.

    The gate writes it for every file and refusal. A web route calls it itself
    only when it refuses before there is a list to export."""
    from dotmac_kernel.audit import MissingAuditActorError, write_audit_event

    if entry.job:
        job = _running_job(db, entry.job)
        kind, who, label = "system", job, f"job: {job}"
    else:
        if not isinstance(entry.actor_id, str) or not entry.actor_id.strip():
            # Unnamed, an export is refused, not recorded.
            raise MissingAuditActorError("an export names the person who took it")
        kind, who, label = "user", entry.actor_id, None
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type=kind,
        actor_id=who,
        actor_label=label,
        action=EXPORT_ACTION,
        entity_type="list",
        entity_id=entry.list_code,
        details={
            "columns": list(entry.columns),
            "filters": dict(entry.filters),
            "searched": entry.searched,
            "row_count": entry.row_count,
            "format": entry.file_format,
            **({"refused": entry.refused} if entry.refused else {}),
            **({"reason": entry.reason} if entry.reason else {}),
            **(
                {"layout": entry.layout, "layout_version": entry.layout_version}
                if entry.layout
                else {}
            ),
            **({"file_kind": entry.file_kind} if entry.file_kind else {}),
            **({"file_sha256": entry.file_sha256} if entry.file_sha256 else {}),
            **({"period_start": entry.period_start} if entry.period_start else {}),
            **({"period_end": entry.period_end} if entry.period_end else {}),
            **({"chosen": entry.chosen} if entry.chosen else {}),
            **({"currencies": list(entry.currencies)} if entry.currencies else {}),
            **({"parts": [dict(p) for p in entry.parts]} if entry.parts else {}),
        },
    )


def shown_text(value: Any, display: Any = None) -> Any:
    """What the screen shows for a cell: a link or a badge is its label, never the
    mapping that carries it; a moment is in the tenant's zone and format."""
    if isinstance(value, Mapping):
        label = value.get("label")
        return "" if label is None else label
    if display is not None and isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(display.timezone).strftime(display.datetime_format)
    if display is not None and isinstance(value, date):
        return value.strftime(display.date_format)
    return value


def _cell(row: Mapping[str, Any], key: str) -> Any:
    """The row's value; a row without the key refuses the file, so that no column
    is silently empty. A key present with ``None`` is a blank cell."""
    try:
        return row[key]
    except KeyError:
        raise ExportRefused(f"a row has no column {key!r}") from None


def _status_keys(key: str) -> tuple[str, ...]:
    """Every key a status column may come from (``status_code_of``)."""
    return (key, f"{key}_code", *(("status_code",) if key == "status" else ()))


def write_csv(
    headers: Sequence[str],
    keys: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    display: Any = None,
    *,
    delimiter: str = ",",
    bom: bool = False,
) -> bytes:
    """The CSV bytes. Header labels are made safe like any other text. ``bom``
    puts a byte-order mark in front, for programs that guess the encoding. Every
    row has every key, or the file is refused (``ExportRefused``)."""
    from dotmac_kernel.tabular import check_separator

    out = io.StringIO(newline="")
    writer = csv.writer(
        out, delimiter=check_separator(delimiter), lineterminator="\r\n"
    )
    writer.writerow([safe_cell(label) for label in headers])
    for row in rows:
        writer.writerow(
            [safe_cell(shown_text(_cell(row, key), display)) for key in keys]
        )
    return out.getvalue().encode("utf-8-sig" if bom else "utf-8")


def status_code_of(row: Mapping[str, Any], key: str) -> Any:
    """The stable code behind a status cell, whatever word the screen shows."""
    explicit = row.get(f"{key}_code")
    if explicit is None and key == "status":
        explicit = row.get("status_code")
    if explicit is not None:
        return getattr(explicit, "value", explicit)
    cell = row.get(key)
    if isinstance(cell, Mapping):
        return cell.get("code", cell.get("value", ""))
    return "" if cell is None else cell


def settings_export_limit(db: Session, tenant_id: UUID) -> int:
    """The limit from the Kernel's settings (``lists/export_row_limit``)."""
    return int(resolve(db, EXPORT_ROW_LIMIT, tenant_id=tenant_id))


#: The one source of the limit in this process.
_limit_source: Callable[[Session, UUID], int] = settings_export_limit


def install_export_limit(source: Callable[[Session, UUID], int]) -> None:
    """An app that keeps its settings elsewhere hands the gate its limit, once,
    as it is composed. Installing the same function again does nothing; a second
    source is refused. The source reads inside a savepoint; it must let its
    errors out and never commit or roll back the session."""
    global _limit_source
    if _limit_source not in (settings_export_limit, source):
        raise ValueError("an export has one source of its limit, already installed")
    _limit_source = source


def _cause(exc: Exception) -> str:
    """What failed, for the log: the class and the error's own code. Never its
    message, which can hold row values."""
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__} ({code})" if code else type(exc).__name__


def export_limit(db: Session, tenant_id: UUID) -> int:
    """The limit from the installed source; unknown is refused, never unlimited."""
    try:
        # A read that fails must not spoil the caller's transaction: the refusal
        # is still recorded in it, and what was entered before is kept.
        # The claimable savepoint: a host's command boundary may refuse any
        # other completion.
        with conflict_savepoint(db):
            limit = _limit_source(db, tenant_id)
    except Exception as exc:
        _log.warning("export limit cannot be read: %s", _cause(exc))
        raise ExportLimitUnknown("the export limit cannot be read") from exc
    most = EXPORT_ROW_LIMIT.max_value or 0
    if type(limit) is not int or not 1 <= limit <= most:
        raise ExportLimitUnknown(f"the export limit is not a whole number to {most}")
    return limit


_XLSX_TYPE: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
#: What a file name may not hold, after paths and control characters are gone.
_UNSAFE_IN_NAME: Final = re.compile(r"[^A-Za-z0-9._ ()-]")
_NAME_LENGTH: Final = 200


def _file_name(given: str, fallback: str, extension: str = "") -> str:
    """``given`` as a plain file name: no directory, control or other character a
    header or a file system reads. ``extension`` is added when it is missing."""
    name = given.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if not unicodedata.category(c).startswith("C"))
    name = _UNSAFE_IN_NAME.sub("_", name).strip(" .")
    suffix = f".{extension}" if extension else ""
    if suffix and name.lower().endswith(suffix):
        name, suffix = name[: -len(suffix)], name[-len(suffix) :]
    elif not suffix and "." in name:
        name, _, found = name.rpartition(".")
        suffix = f".{found}"
    stem = name.strip(" .") or _FILENAME.sub("_", fallback.lower()) or "export"
    return stem[: max(_NAME_LENGTH - len(suffix), 1)] + suffix


_PERIOD: Final = re.compile(r"(\d{4}-\d\d-\d\d)?\.\.(\d{4}-\d\d-\d\d)?")
_RECORD_ID: Final = re.compile(
    r"\d+|none|[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
)


def _harmless(ctx: ListContext, item: FilterSpec, value: str) -> bool:
    """Whether a value is one the list offered, a record's id or a date range:
    never words a person typed."""
    if item.kind == "date":
        return bool(_PERIOD.fullmatch(value))
    if item.kind == "record":
        return all(_RECORD_ID.fullmatch(part) for part in value.split(","))
    if item.kind == "choice":
        offered = {v for v, _ in filter_options(ctx, item)} | {"none"}
        return all(part in offered for part in value.split(","))
    return False


def _audited(
    ctx: ListContext, spec: ListSpec, filters: Mapping[str, str]
) -> dict[str, str]:
    """The filters as the audit line, which is kept for good, may hold them: a
    typed or unknown value by its filter's name only."""
    declared = {item.key: item for item in spec.filters}
    return {
        name: value if _harmless(ctx, declared[name], str(value)) else ""
        for name, value in filters.items()
        if name in declared
    }


class _Gate:
    """The one gate every export passes: the right, the limit, the audit."""

    def __init__(
        self,
        ctx: ListContext,
        code: str,
        *,
        file_format: str,
        filters: Mapping[str, str] | None = None,
        searched: bool = False,
        reason: str = "",
    ) -> None:
        self.ctx = ctx
        self.code = code
        self.file_format = file_format
        # A value the database could not store in the line is recorded by its
        # name only.
        self.filters = {
            name: "" if "\x00" in str(value) else value
            for name, value in (filters or {}).items()
        }
        self.searched = searched
        self.reason = reason
        self.columns: tuple[str, ...] = ()
        self.layout = ""
        self.layout_version: int | None = None
        self.file_kind = ""
        self.file_sha256 = ""
        self.content_sha256 = ""
        self.period: tuple[date | None, date | None] = (None, None)
        self.chosen = 0
        self.currencies: tuple[str, ...] = ()
        self.totals: tuple[tuple[str, str, Decimal], ...] = ()
        self.parts: tuple[Mapping[str, object], ...] = ()

    def _entry(self, row_count: int, refused: str = "") -> ExportAudit:
        actor = self.ctx.actor
        return ExportAudit(
            actor_id=self.ctx.actor_id,
            job=actor.name if isinstance(actor, ExportJob) else "",
            list_code=self.code,
            columns=self.columns,
            filters=self.filters,
            searched=self.searched,
            row_count=row_count,
            file_format=self.file_format,
            refused=refused,
            reason=self.reason,
            layout=self.layout,
            layout_version=self.layout_version,
            file_sha256=self.file_sha256,
            file_kind=self.file_kind,
            period_start=self.period[0].isoformat() if self.period[0] else "",
            period_end=self.period[1].isoformat() if self.period[1] else "",
            chosen=self.chosen,
            currencies=self.currencies,
            parts=self.parts,
        )

    def _record(self, entry: ExportAudit) -> None:
        record_export(self.ctx.db, self.ctx.tenant_id, entry)

    def refuse(
        self, why: str, error: ExportRefused, row_count: int = 0
    ) -> ExportRefused:
        self._record(self._entry(row_count, why))
        return error

    def guard(self, build: Callable[[], _T], counted: Callable[[], int]) -> _T:
        """Run what reads the app's rows and writes them. Any failure is a refusal
        with its audit line. Only the writers' and the gate's own words go on."""
        from dotmac_kernel.dataset_query import ReaderNotConfigured
        from dotmac_kernel.tabular import TabularRefused

        error: ExportRefused
        try:
            # A failed read must not spoil the transaction the refusal goes in.
            with conflict_savepoint(self.ctx.db):
                return build()
        except ExportTooLarge as exc:
            why, error, rows = "limit", ExportTooLarge(exc.count, exc.limit), exc.count
        except ExportChanged:
            why, error, rows = "changed", ExportChanged(), counted()
        except (TabularRefused, _CellRefused, ReaderNotConfigured) as exc:
            why, error, rows = "content", ExportRefused(str(exc)), counted()
        except Exception as exc:
            _log.warning("export %s refused: %s", self.code, _cause(exc))
            why, error, rows = "content", ExportRefused(_UNWRITABLE), counted()
        # Raised out here, so the original travels with neither.
        raise self.refuse(why, error, rows)

    def attempt(self, build: Callable[[], _T], row_count: int) -> _T:
        """As ``guard``, for an app's renderer: the failure is recorded and the
        app's own error goes on unchanged, so that it can act on its kind."""
        try:
            with conflict_savepoint(self.ctx.db):
                return build()
        except Exception:
            self._record(self._entry(row_count, "failed"))
            raise

    def require(self, *permissions: str | None) -> None:
        for permission in permissions:
            if not permission or not self.ctx.can(permission):
                raise self.refuse("permission", ExportForbidden(self.code))

    def limit(self) -> int:
        try:
            return export_limit(self.ctx.db, self.ctx.tenant_id)
        except ExportLimitUnknown as exc:
            raise self.refuse("limit", exc) from exc

    def release(
        self, body: bytes, filename: str, media_type: str, row_count: int
    ) -> ExportResult:
        """The entry first; if it cannot be written there is no file."""
        self._record(self._entry(row_count))
        return ExportResult(
            body=body,
            filename=filename,
            headers={
                **EXPORT_HEADERS,
                "Content-Type": media_type,
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
            row_count=row_count,
            layout=self.layout,
            layout_version=self.layout_version,
            file_sha256=self.file_sha256,
            currencies=self.currencies,
            content_sha256=self.content_sha256,
            totals=self.totals,
            fields=self.columns,
            parts=self.parts,
        )


class _Counter:
    """Counts the rows as the writer takes them and stops one past the limit."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.rows = 0

    def add(self, count: int = 1) -> None:
        self.rows += count
        if self.rows > self.limit:
            raise ExportTooLarge(self.rows, self.limit)

    def through(self, rows: Iterable[Any]) -> Iterator[Any]:
        for row in rows:
            self.add()
            yield row


def _excel_value(value: Any) -> Any:
    """What the CSV would write as text is text in Excel too. A float is left
    alone: the Excel writer refuses it rather than round it unseen."""
    if value is None or isinstance(value, str | int | float | Decimal | date):
        return value
    if isinstance(value, Enum) and isinstance(value.value, str):
        return value.value
    return str(value)


def _excel(
    headers: Sequence[str],
    keys: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    display: Any,
    row_limit: int,
) -> bytes:
    """The workbook. Each cell is what its value is: a real number or date stays
    one, and text (``-``, an account number) stays text, whatever else is in its
    column."""
    from dotmac_kernel.datasets import ColumnType, SourceColumn
    from dotmac_kernel.tabular import Sheet, xlsx_bytes

    values = [
        [_excel_value(shown_text(_cell(row, key), display)) for key in keys]
        for row in rows
    ]
    columns = [
        SourceColumn(name=str(index), type=ColumnType.DECIMAL, label=label)
        for index, label in enumerate(headers)
    ]
    return xlsx_bytes([Sheet(columns, values)], row_limit=row_limit)


@private_reads.gathered()
def export_list(
    ctx: ListContext,
    spec: ListSpec,
    query: Any,
    *,
    catalogue: ColumnCatalogueSpec,
    columns: EffectiveColumns,
    filters: Mapping[str, str],
    search: str | None = None,
    display: Any = None,
    file_format: str = "csv",
    delimiter: str = ",",
    bom: bool = False,
    filename: str | None = None,
) -> ExportResult:
    """Build the export, or refuse.

    Needs BOTH the list's read permission and its export permission, from
    ``ctx``. Column permissions are checked again here, whatever ``columns``
    holds: only exportable columns the context may see are written. ``filters``
    are the active declared filters (an undeclared one is refused); ``search`` is
    the free text, used for the query by the caller and never written anywhere
    here: the audit records only that a search was used. ``file_format`` is
    ``csv`` or ``xlsx``; ``delimiter`` and ``bom`` apply to CSV only.
    ``filename`` replaces the name made from the list code; it is cleaned.
    One audit entry is written, for the file or for the refusal."""
    from dotmac_kernel.tabular import SEPARATORS

    declared = {f.key for f in spec.filters}
    chosen: list[Any] = []
    gate = _Gate(
        ctx,
        spec.code,
        file_format=file_format if file_format in ("csv", "xlsx") else "",
        filters=_audited(ctx, spec, filters),
        searched=bool(search and search.strip()),
    )
    refuse = gate.refuse
    gate.require(spec.read, spec.export_permission)
    if file_format not in ("csv", "xlsx"):
        raise refuse("format", ExportRefused("the format is csv or xlsx"))
    if delimiter not in SEPARATORS or (
        file_format != "csv" and (delimiter != "," or bom)
    ):
        raise refuse("format", ExportRefused("not a separator or option of the format"))
    unknown = sorted(set(filters) - declared)
    if unknown:
        raise refuse("filter", ExportRefused(f"undeclared filter(s): {unknown}"))
    allowed = {
        c.key
        for c in catalogue.columns
        if c.exportable and (c.permission is None or ctx.can(c.permission))
    }
    chosen.extend(c for c in columns.columns if c.key in allowed)
    gate.columns = tuple(c.key for c in chosen)
    if not chosen:
        raise refuse("columns", ExportForbidden(spec.code))
    limit = gate.limit()
    # A renamed word must not mislead a file: every status column is followed by
    # its stable code, under a header made from the column key.
    kinds = {c.key: c.kind for c in catalogue.columns}
    total = 0

    def build() -> bytes:
        nonlocal total
        total = counted = spec.reader.count(ctx, query)
        if total > limit:
            raise ExportTooLarge(total, limit)
        # One past the limit, so that a list grown past it since is seen.
        found = spec.reader.rows(ctx, query, limit=limit + 1)
        total = len(found)
        if total > limit:
            raise ExportTooLarge(total, limit)
        if total != counted:
            raise ExportChanged()
        headers: list[str] = []
        keys: list[str] = []
        rows = [dict(r) for r in found]
        for c in chosen:
            status = kinds.get(c.key) == "status"
            sources = _status_keys(c.key) if status else (c.key,)
            if any(all(k not in r for k in sources) for r in rows):
                raise _CellRefused(f"a row has no column {c.key!r}")
            headers.append(c.label)
            keys.append(c.key)
            if status:
                code_key = f"{c.key}__code"
                headers.append(f"{c.key}_code")
                keys.append(code_key)
                for r in rows:
                    r[code_key] = status_code_of(r, c.key)
                    # Only the code came: the shown word is blank.
                    r.setdefault(c.key, None)
        if file_format == "csv":
            return write_csv(headers, keys, rows, display, delimiter=delimiter, bom=bom)
        return _excel(headers, keys, rows, display, limit)

    body = gate.guard(build, lambda: total)
    name = _file_name(
        filename or _FILENAME.sub("_", spec.code.lower()), spec.code, file_format
    )
    media_type = EXPORT_HEADERS["Content-Type"] if file_format == "csv" else _XLSX_TYPE
    return gate.release(body, name, media_type, total)


@private_reads.gathered()
def export_workbook(
    ctx: ListContext,
    sheets: Sequence[Sheet],
    *,
    code: str,
    read: str,
    permission: str,
    filename: str,
    filters: Mapping[str, str] | None = None,
) -> ExportResult:
    """An Excel workbook the app has described itself, through the gate.

    Needs ``read`` and the export ``permission``. The limit counts the data rows
    of every sheet. ``filters`` are recorded as given (never put search text in
    them). What a column may show to whom is the caller's to decide: the sheets
    are written as they are, with the normal formula protection."""
    from dotmac_kernel.tabular import xlsx_bytes

    gate = _Gate(ctx, code, file_format="xlsx", filters=filters)
    gate.require(read, permission)
    gate.columns = tuple(c.name for sheet in sheets for c in sheet.columns)
    counter = _Counter(gate.limit())
    body = gate.guard(
        lambda: xlsx_bytes(
            [replace(sheet, rows=counter.through(sheet.rows)) for sheet in sheets],
            row_limit=counter.limit,
        ),
        lambda: counter.rows,
    )
    return gate.release(
        body, _file_name(filename, code, "xlsx"), _XLSX_TYPE, counter.rows
    )


@private_reads.gathered()
def export_csv_sections(
    ctx: ListContext,
    sections: Sequence[CsvSection],
    *,
    code: str,
    read: str,
    permission: str,
    filename: str,
    filters: Mapping[str, str] | None = None,
    delimiter: str = ",",
    bom: bool = False,
) -> ExportResult:
    """Several tables in one CSV, through the gate.

    As ``export_workbook``; the limit counts data rows and the lines above the
    tables."""
    from dotmac_kernel.tabular import SEPARATORS, csv_sections

    gate = _Gate(ctx, code, file_format="csv", filters=filters)
    gate.require(read, permission)
    if delimiter not in SEPARATORS:
        raise gate.refuse("format", ExportRefused("not a usable separator"))
    if not sections:
        raise gate.refuse("content", ExportRefused("a file needs a table"))
    gate.columns = tuple(c.name for section in sections for c in section.columns)
    counter = _Counter(gate.limit())

    def build() -> bytes:
        counter.add(sum(len(section.above) for section in sections))
        return b"".join(
            csv_sections(
                [replace(x, rows=counter.through(x.rows)) for x in sections],
                row_limit=counter.limit,
                delimiter=delimiter,
                bom=bom,
            )
        )

    body = gate.guard(build, lambda: counter.rows)
    return gate.release(
        body,
        _file_name(filename, code, "csv"),
        EXPORT_HEADERS["Content-Type"],
        counter.rows,
    )


def _fixed_text(value: object, line_breaks: bool = False) -> str:
    """A cell of a fixed file, exactly as given; else ``ValueError``.
    ``line_breaks`` allows ``\\n`` and ``\\r\\n``, never a lone ``\\r``."""
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = str.__str__(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("an amount that is not a finite number")
        text = format(value, "f")
    elif isinstance(value, int) and not isinstance(value, bool):
        text = str(int(value))
    else:
        raise ValueError(f"a {type(value).__name__} value in a fixed file")
    checked = text.replace("\r\n", "").replace("\n", "") if line_breaks else text
    if _FIXED_REFUSED.search(checked):
        raise ValueError("a control, line-break or byte-order character")
    return text


def _known_kinds(gate: _Gate, kinds: Sequence[ColumnType]) -> None:
    """Before any row is read: a kind that is not known would check nothing."""
    from dotmac_kernel.datasets import ColumnType

    if not all(isinstance(kind, ColumnType) for kind in kinds):
        raise gate.refuse(
            "format", ExportRefused("every kind of a fixed column is a ColumnType")
        )


def _fixed_cell(
    value: object,
    kinds: Sequence[ColumnType],
    column: int,
    line_breaks: Sequence[int] = (),
) -> str:
    """The text of one cell of a fixed file under its column's stated kind."""
    from dotmac_kernel.datasets import ColumnType

    if column > len(kinds):
        raise ValueError("no kind is stated for this column")
    text = _fixed_text(value, column in line_breaks)
    numbers = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
    if kinds[column - 1] in numbers and _NOT_FINITE.fullmatch(text):
        raise ValueError("an amount that is not a finite number")
    return text


def _line(row: Sequence[object] | ShortLine) -> tuple[Sequence[object], bool]:
    """The cells of one line, and whether it is short on purpose."""
    if isinstance(row, ShortLine):
        return row.cells, True
    return row, False


def _full_line(number: int, cells: Sequence[object], width: int) -> None:
    """A fixed layout has every column unless a line is declared a ``ShortLine``;
    else a short line would be padded or read wrongly."""
    if len(cells) < width:
        raise _CellRefused(f"row {number}: {len(cells)} of {width} columns")


def _usable_widths(widths: object, count: int) -> bool:
    return (
        isinstance(widths, list | tuple)
        and len(widths) == count
        and all(type(w) in (int, float) and 0 < w <= 255 for w in widths)
    )


def export_rendered_file(
    ctx: ListContext,
    render: Callable[[], tuple[bytes, int]],
    *,
    code: str,
    read: str,
    permission: str,
    row_count: int,
    max_rows: int,
    filename: str,
    csv_available: bool,
    filters: Mapping[str, str] | None = None,
) -> ExportResult:
    """A PDF the app renders itself, through the gate.

    Needs ``read`` and the export ``permission``. ``row_count`` is every row the
    PDF will print, counted in full by the caller: not the length of a list
    already cut. It is refused above ``max_rows`` (the most one PDF may hold) or
    the export limit, whichever is lower, **before** ``render`` is called, and
    never cut. ``csv_available`` says the same list can be taken as CSV; the
    refusal points there only when the export limit would let it through.

    ``render`` returns the PDF and the number of rows it printed. A number that
    differs from ``row_count`` is refused (``ExportChanged``) and nothing is
    handed out. The gate cannot look inside the PDF: the number is the
    renderer's word, so take it from what was laid out, not from the count.

    What ``render`` raises goes to the caller unchanged, so an app can retry a
    busy renderer, after an entry ``failed`` with no words of the error. As with
    every refusal the entry is in the caller's transaction: **commit it, then let
    the error go on.** A caller that rolls back, or closes the session, loses the
    entry; nothing inside its transaction can prevent that. A file is recorded
    before it is returned."""
    gate = _Gate(ctx, code, file_format="pdf", filters=filters)
    gate.require(read, permission)
    return _pdf(
        gate,
        render,
        row_count=row_count,
        max_rows=max_rows,
        export_rows=None,
        filename=filename,
        csv_available=csv_available,
    )


def _pdf(
    gate: _Gate,
    render: Callable[[], tuple[bytes, int]],
    *,
    row_count: int,
    max_rows: int,
    export_rows: int | None,
    filename: str,
    csv_available: bool,
    digest: bool = False,
) -> ExportResult:
    """The count, limit and renderer checks of every PDF; the right is checked."""
    if type(row_count) is not int or row_count < 0:
        raise gate.refuse("content", ExportRefused("the rows were not counted"))
    if export_rows is None:
        export_rows = gate.limit()
    if type(max_rows) is not int or max_rows < 1:
        raise gate.refuse(
            "limit", ExportLimitUnknown("the PDF limit is not a whole number")
        )
    limit = min(max_rows, export_rows)
    if row_count > limit:
        csv_takes_it = csv_available and row_count <= export_rows
        raise gate.refuse(
            "limit",
            ExportPdfTooLarge(row_count, limit, csv=csv_takes_it),
            row_count,
        )

    def rendered() -> tuple[bytes, int]:
        body, printed = render()
        return body, printed

    body, printed = gate.attempt(rendered, row_count)
    if type(printed) is not int or printed != row_count:
        raise gate.refuse("changed", ExportChanged(), row_count)
    if not isinstance(body, bytes) or not body.startswith(b"%PDF-"):
        raise gate.refuse(
            "content", ExportRefused("the rows could not be written"), row_count
        )
    if digest:
        gate.file_sha256 = hashlib.sha256(body).hexdigest()
    return gate.release(
        body, _file_name(filename, gate.code, "pdf"), "application/pdf", row_count
    )


def export_fixed_workbook(
    ctx: ListContext,
    rows: Iterable[Sequence[object] | ShortLine],
    *,
    code: str,
    read: str,
    permission: str,
    reason: str,
    filename: str,
    kinds: Sequence[ColumnType],
    formats: Sequence[str | None] | None = None,
    sheet_name: str = "Sheet1",
    filters: Mapping[str, str] | None = None,
    column_widths: Sequence[float] | Literal["auto"] | None = "auto",
) -> ExportResult:
    """An Excel sheet whose layout a bank or an authority fixed.

    As ``export_fixed_file``: no formula protection is added to text (an Excel
    text cell is never a formula), a ``reason`` is required, ``rows`` are all the
    lines and every line counts. A line has every column (``None`` for an empty
    cell) unless it is given as a ``ShortLine``. ``formats`` states the Excel
    number format of each column (``@`` for text), header cells included. A
    number stays a number in a number column and a date stays a date in a date
    column; a float, a number Excel cannot hold exactly, or a date it cannot hold
    refuses the file.

    ``column_widths``: ``"auto"`` sizes every column to what it holds; ``None``
    writes no width at all, for a layout that states none; or one width per
    column kind, above 0 and at most 255."""
    from dotmac_kernel.tabular import NO_CELL, fixed_cell_value, fixed_xlsx

    gate = _Gate(ctx, code, file_format="fixed", filters=filters, reason=reason.strip())
    gate.require(read, permission)
    if not gate.reason:
        raise gate.refuse("reason", ExportRefused("a fixed file needs a reason"))
    _known_kinds(gate, kinds)
    if not kinds or (formats is not None and len(formats) != len(kinds)):
        raise gate.refuse("format", ExportRefused("one format per column kind"))
    stated = None if column_widths == "auto" else column_widths
    if stated is not None and not _usable_widths(stated, len(kinds)):
        raise gate.refuse("format", ExportRefused("one usable width per column kind"))
    counter = _Counter(gate.limit())

    def checked() -> Iterator[list[object]]:
        for number, row in enumerate(counter.through(rows), start=1):
            given, short = _line(row)
            cells: list[object] = []
            for column, value in enumerate(given, start=1):
                try:
                    if column > len(kinds):
                        raise ValueError("no kind is stated for this column")
                    if not fixed_cell_value(value, kinds[column - 1]):
                        _fixed_cell(value, kinds, column)
                    cells.append(value)
                except ValueError as exc:
                    raise _CellRefused(
                        f"row {number}, column {column}: {exc}"
                    ) from None
            if short:
                cells += [NO_CELL] * (len(kinds) - len(cells))
            _full_line(number, cells, len(kinds))
            yield cells

    body = gate.guard(
        lambda: fixed_xlsx(
            kinds,
            checked(),
            formats,
            name=sheet_name,
            row_limit=counter.limit,
            column_widths=stated,
            with_widths=column_widths is not None,
        ),
        lambda: counter.rows,
    )
    return gate.release(
        body, _file_name(filename, code, "xlsx"), _XLSX_TYPE, counter.rows
    )


def export_fixed_file(
    ctx: ListContext,
    rows: Iterable[Sequence[object] | ShortLine],
    *,
    code: str,
    read: str,
    permission: str,
    reason: str,
    filename: str,
    kinds: Sequence[ColumnType],
    filters: Mapping[str, str] | None = None,
    delimiter: str = ",",
    line_breaks: Sequence[int] = (),
) -> ExportResult:
    """A delimited file whose layout a bank or an authority fixed.

    **No formula protection**: cells are written exactly as given, so use it only
    where the receiver requires that, and say why in ``reason`` (audited). Lists
    for people go through ``export_list``. ``kinds`` states what each column holds,
    left to right: in a number or amount column the spellings of "not a number"
    and infinity are refused as text too. ``rows`` are all the lines, header
    lines included, of text, whole numbers, finite ``Decimal`` or ``None``; a
    float, any other type, a control, line-break or byte-order character refuses
    the whole file, naming the row and column. CRLF lines, UTF-8, quoted only
    where needed. A line has every column (``None`` for an empty cell) unless it
    is given as a ``ShortLine``, which is written with no commas added. The same
    gate as every export; every line counts.

    ``line_breaks`` names, by number from 1, the columns where a cell may hold
    ``\\n`` or ``\\r\\n``; such a cell is quoted and written as given."""
    from dotmac_kernel.tabular import SEPARATORS

    gate = _Gate(
        ctx,
        code,
        file_format="fixed",
        filters=filters,
        reason=reason.strip(),
    )
    gate.require(read, permission)
    if not gate.reason:
        raise gate.refuse("reason", ExportRefused("a fixed file needs a reason"))
    if delimiter not in SEPARATORS:
        raise gate.refuse("format", ExportRefused("not a usable separator"))
    _known_kinds(gate, kinds)
    if not isinstance(line_breaks, list | tuple) or not all(
        type(n) is int and 1 <= n <= len(kinds) for n in line_breaks
    ):
        raise gate.refuse(
            "format", ExportRefused("line breaks name columns by number, from 1")
        )
    counter = _Counter(gate.limit())
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\r\n")

    def build() -> bytes:
        for number, row in enumerate(counter.through(rows), start=1):
            given, short = _line(row)
            cells: list[str] = []
            for column, value in enumerate(given, start=1):
                try:
                    cells.append(_fixed_cell(value, kinds, column, line_breaks))
                except ValueError as exc:
                    # Where, never what: the value may be private.
                    raise _CellRefused(
                        f"row {number}, column {column}: {exc}"
                    ) from None
            if not short:
                _full_line(number, cells, len(kinds))
            writer.writerow(cells)
        return out.getvalue().encode("utf-8")

    body = gate.guard(build, lambda: counter.rows)
    return gate.release(
        body,
        _file_name(filename, code),
        EXPORT_HEADERS["Content-Type"],
        counter.rows,
    )


__all__ = [
    "EXPORT_ACTION",
    "EXPORT_HEADERS",
    "ExportAudit",
    "ExportChanged",
    "ExportForbidden",
    "ExportJob",
    "ExportLimitUnknown",
    "ExportPdfTooLarge",
    "ExportRefused",
    "ExportResult",
    "ExportTooLarge",
    "ShortLine",
    "export_csv_sections",
    "export_fixed_file",
    "export_fixed_workbook",
    "export_limit",
    "export_list",
    "export_rendered_file",
    "export_workbook",
    "install_export_limit",
    "is_plain_number",
    "original_cell",
    "record_export",
    "safe_cell",
    "settings_export_limit",
    "status_code_of",
    "write_csv",
]
