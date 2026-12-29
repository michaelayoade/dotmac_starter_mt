"""What the import pages do. No page decides anything of its own: the engine
asks every right again, and these functions only gather what it needs and what
is shown. Nothing here completes the transaction."""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from dotmac_files import DeclaredFileStore
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.automation_port import ScheduledRule, scheduled_rules
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import SourceColumn
from dotmac_kernel.doctype import kind_named
from dotmac_kernel.list_export import (
    ExportResult,
    export_csv_sections,
    original_cell,
)
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from dotmac_kernel.tabular import CsvSection, TemplateColumn, template_bytes
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_imports import isolated
from dotmac_imports.access import (
    SEE_ALL_PERMISSION,
    ImportCaller,
    held_rights,
    kind_rights,
    require_rights,
    starter_of,
)
from dotmac_imports.contracts import (
    ColumnMapping,
    ImportMode,
    ImportRefused,
    ImportRunView,
    MalformedSource,
    RowStatus,
    SourceDocument,
)
from dotmac_imports.definitions import not_by_file
from dotmac_imports.documents import Place, blocks, flatten, is_document
from dotmac_imports.files import FILE_USE_CODE, keep_file, read_source
from dotmac_imports.host import ImportHost
from dotmac_imports.kinds import ImportKind, all_kinds, get_kind
from dotmac_imports.layouts import (
    LayoutRefused,
    keep_layout,
    layouts_of,
    mapping_of,
)
from dotmac_imports.matching import recall, remember
from dotmac_imports.models import ImportRun, ImportRunRow
from dotmac_imports.reading import get_run, get_run_rows
from dotmac_imports.records import refused_documents, split_numbers
from dotmac_imports.service import (
    assign_work,
    create_dry_run,
    promote,
    read_choices,
    request_cancel,
    row_limit_spec,
    set_mapping,
)
from dotmac_imports.settings import DATE_ORDER, DECIMAL_SIGN
from dotmac_imports.tabular import (
    MAX_HEADING_ROW,
    _decode_csv_rows,
    auto_map,
    headings_of,
)
from dotmac_imports.undo import (
    TAKEN,
    UNDONE,
    UndoPreview,
    ask_undo,
    last_moment,
    preview,
)
from dotmac_imports.values import Formats
from dotmac_imports.workbook import MAX_FILE_BYTES, is_workbook

STARTED = "imports.run.started"
CANCELLED = "imports.run.cancelled"
AUDIT_ACTIONS = (STARTED, CANCELLED, UNDONE, TAKEN)
_ENTITY = "import_run"
_SAMPLE_ROWS = 5
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_XLS = "application/vnd.ms-excel"


class Refused(Exception):
    """Refused at the form, in words a person can act on. Holds no file text."""

    def __init__(self, message: str, field: str = "file") -> None:
        self.message = message
        self.field = field
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Person:
    """Who is at the page."""

    db: Session
    host: ImportHost
    caller: ImportCaller
    name: str

    @property
    def tenant_id(self) -> UUID:
        return self.caller.tenant_id


@dataclass(frozen=True, slots=True)
class Upload:
    name: str
    data: bytes


def usable_kinds(at: Person) -> tuple[ImportKind, ...]:
    """The kinds this person may import now, by name."""
    kinds = all_kinds()
    asked = [right for k in kinds for right in (k.permission, *k.also)]
    held = held_rights(at.db, at.caller, asked)
    usable = (k for k in kinds if {k.permission, *k.also} <= set(held))
    return tuple(sorted(usable, key=_name))


def closed_for(at: Person) -> list[tuple[str, str]]:
    """What this person could import and no file may make, with why."""
    closed = not_by_file()
    held = set(
        held_rights(
            at.db, at.caller, [right for _, asked, _ in closed for right in asked]
        )
    )
    return [(name, why) for name, asked, why in closed if set(asked) <= held]


def _name(kind: ImportKind) -> str:
    return kind.name


def usable_kind(at: Person, code: str) -> ImportKind:
    for kind in usable_kinds(at):
        if kind.code == code:
            return kind
    raise ImportRefused("right_missing", "no import of that kind")


def default_formats(at: Person) -> Formats:
    return Formats(
        resolve_strict(at.db, DATE_ORDER, scope=SettingScope.tenant(at.tenant_id)),
        resolve_strict(at.db, DECIMAL_SIGN, scope=SettingScope.tenant(at.tenant_id)),
    )


def audit(at: Person, action: str, run_id: UUID, **details: object) -> None:
    write_audit_event(
        at.db,
        tenant_id=at.tenant_id,
        actor_party_id=at.caller.person_id,
        actor_type="user",
        actor_id=str(at.caller.person_id),
        actor_label=at.name,
        action=action,
        entity_type=_ENTITY,
        entity_id=str(run_id),
        details=details or None,
    )


# -- files -------------------------------------------------------------------


def _store(
    at: Person, name: str, media: str, data: bytes, delimiter: str = ","
) -> SourceDocument:
    store = DeclaredFileStore(at.host.storage, FILE_USE_CODE)
    scope = TenantScope(at.tenant_id)
    prepared = store.upload(
        scope=scope,
        policy=store.policy(at.db, scope=scope),
        filename=name,
        media_type=media,
        chunks=(data,),
    )
    file_id = store.stage(at.db, prepared)
    keep_file(at.db, tenant_id=at.tenant_id, file_id=file_id, now=datetime.now(UTC))
    return SourceDocument(
        file_id,
        prepared.checksum_sha256.removeprefix("sha256:"),
        delimiter=delimiter,
    )


def _keep_original(at: Person, name: str, data: bytes) -> SourceDocument:
    """Keep the workbook for reading it again, under the extension of the format
    it is in. It is never given back to anyone: it may hold programs or hidden
    content, whatever was left out of the copy."""
    stem, dot, _ = name.rpartition(".")
    stem = stem if dot else name
    if data[:4] == b"PK\x03\x04":
        return _store(at, f"{stem}.xlsx", _XLSX, data)
    return _store(at, f"{stem}.xls", _XLS, data)


def _bytes(at: Person, file_id: UUID) -> bytes:
    return read_source(at.db, at.host.storage, tenant_id=at.tenant_id, file_id=file_id)


def _text_headings(kind: ImportKind, mapping: ColumnMapping) -> set[str]:
    keeps = {
        f.name
        for f in kind.fields.fields
        if f.keeps_text or f.value_type == "reference"
    }
    return {source for target, source in mapping.pairs if target in keeps}


def _row_count(data: bytes, delimiter: str, heading_row: int) -> int:
    reader = csv.reader(
        io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter
    )
    try:
        return sum(
            1
            for number, row in enumerate(reader, 1)
            if number > heading_row and any(cell.strip() for cell in row)
        )
    except csv.Error:
        raise MalformedSource("the file's quotation marks do not add up") from None


def _row_limit_of(at: Person, kind: ImportKind, atomic: bool) -> int:
    spec = row_limit_spec(kind, atomic)
    return resolve_strict(at.db, spec, scope=SettingScope.tenant(at.tenant_id))


def _most_rows(at: Person, kind: ImportKind) -> int:
    """No way of saving this kind takes more, so no sheet is read further."""
    most = _row_limit_of(at, kind, True)
    if kind.good_rows_permitted:
        most = max(most, _row_limit_of(at, kind, False))
    return most


def _within_limit(at: Person, kind: ImportKind, mode: ImportMode, rows: int) -> None:
    def limit(atomic: bool) -> int:
        return _row_limit_of(at, kind, atomic)

    most = limit(mode == ImportMode.ALL_OR_NOTHING)
    if rows <= most:
        return
    message = f"{rows} rows; the limit is {most}."
    if (
        mode == ImportMode.ALL_OR_NOTHING
        and kind.good_rows_permitted
        and rows <= limit(False)
    ):
        message += " Only the good rows takes this file."
    raise Refused(message)


def _missing(kind: ImportKind, mapping: ColumnMapping) -> bool:
    return any(f.required and f.name not in mapping.fields for f in kind.fields.fields)


def samples(data: bytes, delimiter: str, heading_row: int) -> list[dict[str, str]]:
    return _all_rows(data, delimiter, heading_row)[:_SAMPLE_ROWS]


def _all_rows(data: bytes, delimiter: str, heading_row: int) -> list[dict[str, str]]:
    _, rows, _ = _decode_csv_rows(
        data,
        delimiter=delimiter,
        heading_row=heading_row,
        max_rows=1_000_000,
        encoding="utf-8",
    )
    return list(rows)


def _marked(rows: Sequence[Mapping[str, str]]) -> bool:
    return any(original_cell(v) != v for row in rows for v in row.values())


def _document(
    at: Person,
    kind: ImportKind,
    data: bytes,
    book: bool,
    sheet: str,
    formats: Formats,
) -> tuple[bytes, list[Place]] | None:
    """The one file of an export's records and lines; ``None``: a file of
    another shape, read as ever. A workbook whose sheet was chosen is that
    sheet alone."""
    form = kind.documents
    assert form is not None
    stood: list[list[Place]] = []
    if not book:
        try:
            delimiter, _ = headings_of(data)
            parts = blocks(data, delimiter, places=stood)
        except (UnicodeDecodeError, MalformedSource):
            return None  # the ordinary reading says what is wrong with it
    else:
        names = () if sheet else isolated.sheet_names(data)
        if len(names) < 2:
            return None
        keeps = {
            word.rpartition(": ")[2]
            for f in kind.fields.fields
            if f.keeps_text or f.value_type == "reference"
            for word in (f.name, f.heading)
        }
        parts = []
        for name in names:
            converted = isolated.convert(
                data,
                sheet=name,
                heading_row=1,
                text_columns=keeps,
                decimal_sign=formats.decimal_sign,
                max_rows=_most_rows(at, kind),
            )
            held: list[list[Place]] = []
            found = blocks(converted.csv, ",", sheet=name, places=held)
            if not found:
                return None
            parts.append(found[0])
            stood.append(held[0])
    if not is_document(parts, form):
        return None
    places: list[Place] = []
    return flatten(parts, form, stood=stood, places=places), places


# -- a new import ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Begun:
    run_id: UUID
    #: A person still has to match columns or answer a question.
    match: bool


def begin(
    at: Person,
    *,
    kind_code: str,
    upload: Upload | None,
    mode: str,
    sheet: str,
    heading_row: int,
    formats: Formats,
    choices: Mapping[str, str],
    layout: str = "",
) -> Begun:
    kind = usable_kind(at, kind_code)
    if upload is None or not upload.data:
        raise Refused("Choose a file.")
    if len(upload.data) > MAX_FILE_BYTES:
        raise Refused("The file is too large.")
    chosen_mode = ImportMode(mode) if mode in set(ImportMode) else None
    if chosen_mode is None or (
        chosen_mode == ImportMode.GOOD_ROWS and not kind.good_rows_permitted
    ):
        raise Refused("Choose how to save.", "mode")
    picked = None
    if layout:
        offered = layouts_of(at.db, at.tenant_id, kind.code)
        picked = next((one for one in offered if one.key == layout), None)
        if picked is None:
            raise Refused("Choose a layout.", "layout")
        # the layout says how the file is written
        heading_row = picked.skip_rows + 1
        formats = Formats(picked.date_order, picked.decimal_sign)
    name = upload.name.rsplit("/", 1)[-1][-200:] or "file.csv"
    original: SourceDocument | None = None
    book = is_workbook(upload.data)
    joined = places = None
    if kind.documents and heading_row == 1:
        flat = _document(at, kind, upload.data, book, sheet, formats)
        if flat is not None:
            joined, places = flat
    if joined is not None:
        sheet = ""
        delimiter, headings = headings_of(joined)
    elif book:
        read = isolated.read_headings(upload.data, sheet=sheet, heading_row=heading_row)
        sheet, headings = read.sheet, read.headings
        delimiter = ","
    else:
        sheet = ""
        delimiter, headings = headings_of(upload.data, heading_row=heading_row)
    remembered = recall(at.db, at.tenant_id, kind.code, headings)
    known = set(kind.fields.names)
    mapping = auto_map(headings, kind.fields)
    if remembered and {t for t, _ in remembered.mapping} <= known:
        if {s for _, s in remembered.mapping} <= set(headings):
            mapping = ColumnMapping(remembered.mapping)
    # Everything that could refuse the upload is asked before a file is kept:
    # a kept file without its run would stay.
    if not 1 <= heading_row <= MAX_HEADING_ROW:
        raise Refused("The headings are in another row.", "heading_row")
    if picked is not None:
        try:
            mapping = mapping_of(picked, headings, kind.fields)
        except LayoutRefused as refused:
            raise Refused(str(refused), "layout") from None
    require_rights(at.db, at.caller, kind_rights(kind, mapping.fields))
    read_choices(at.db, at.tenant_id, kind, choices, formats)
    kept = data = upload.data
    if joined is not None:
        data = joined
    elif book:
        converted = isolated.convert(
            upload.data,
            sheet=sheet,
            heading_row=heading_row,
            text_columns=_text_headings(kind, mapping),
            decimal_sign=formats.decimal_sign,
            max_rows=_most_rows(at, kind),
        )
        data, kept = converted.csv, converted.kept
    _within_limit(at, kind, chosen_mode, _row_count(data, delimiter, heading_row))
    if book or joined is not None:
        keep = (
            _keep_original(at, name, kept)
            if book
            else _store(at, name, "text/csv", upload.data)
        )
        original = replace(
            keep,
            sent_checksum_sha256=hashlib.sha256(upload.data).hexdigest(),
        )
        source = _store(at, f"{name}.csv", "text/csv", data)
    else:
        source = _store(at, name, "text/csv", data, delimiter)
    ask = (joined is not None or not book) and _marked(
        _all_rows(data, delimiter, heading_row)
    )
    to_match = _missing(kind, mapping) or ask
    run = create_dry_run(
        at.db,
        at.caller,
        kind=kind.code,
        source=source,
        mapping=mapping,
        mode=chosen_mode,
        sheet=sheet,
        file_name=name,
        formats={"date": formats.date_order, "decimal": formats.decimal_sign},
        choices=choices,
        heading_row=heading_row,
        original=original,
        awaiting_match=to_match,
        row_places=places,
    )
    if to_match:
        return Begun(run.id, match=True)
    _start(at, run.id)
    return Begun(run.id, match=False)


def _start(at: Person, run_id: UUID) -> None:
    work_id = at.host.start(at.db, at.tenant_id, run_id)
    if work_id is not None:
        assign_work(at.db, at.caller, run_id=run_id, work_id=work_id)
    audit(at, STARTED, run_id)


@dataclass(frozen=True, slots=True)
class Columns:
    """What the matching page shows."""

    run: ImportRunView
    kind: ImportKind
    headings: tuple[str, ...]
    rows: list[dict[str, str]]
    ask_apostrophe: bool


def columns(at: Person, run_id: UUID) -> Columns:
    run = get_run(at.db, at.caller, run_id=run_id)
    kind = get_kind(run.kind)
    if run.files_released_at is not None:
        raise Refused("The file is no longer kept.")
    # The file's own cells are shown to the person who sent it, and nobody else.
    if run.created_by != str(at.caller.person_id):
        raise ImportRefused("right_missing", "only the person who sent the file")
    data = _bytes(at, run.source_file_id)
    delimiter, headings = headings_of(data, heading_row=run.heading_row)
    every = _all_rows(data, delimiter, run.heading_row)
    return Columns(
        run,
        kind,
        headings,
        every[:_SAMPLE_ROWS],
        # a workbook's run names its sheet; records with lines name none
        (run.original_file_id is None or not run.sheet) and _marked(every),
    )


def may_keep_layouts(at: Person) -> bool:
    try:
        require_rights(at.db, at.caller, ("imports.layout.change",))
    except ImportRefused:
        return False
    return True


def match(
    at: Person,
    run_id: UUID,
    *,
    pairs: Mapping[str, str],
    apostrophe: str,
    keep_as: str = "",
) -> Begun:
    """Use this matching (heading to field), remember it, and check the file."""
    found = columns(at, run_id)
    run, kind = found.run, found.kind
    chosen: dict[str, str] = {}
    for heading, target in pairs.items():
        if not target:
            continue
        if heading not in found.headings or target in chosen:
            raise Refused("A field takes one column.", "columns")
        chosen[target] = heading
    mapping = ColumnMapping.from_mapping(chosen)
    if _missing(kind, mapping):
        raise Refused("Match every required field.", "columns")
    if found.ask_apostrophe and apostrophe not in ("yes", "no"):
        raise Refused("Answer the question.", "apostrophe")
    protective = apostrophe == "yes" if found.ask_apostrophe else None
    if keep_as.strip():
        if not may_keep_layouts(at):
            raise Refused("You can't keep layouts.", "keep_as")
        said = run.formats or {}
        try:
            keep_layout(
                at.db,
                at.tenant_id,
                kind.code,
                keep_as,
                mapping=mapping.pairs,
                date_order=said.get("date", "iso"),
                decimal_sign=said.get("decimal", "point"),
                heading_row=run.heading_row,
            )
        except LayoutRefused as refused:
            raise Refused(str(refused), "keep_as") from None
    # A run already matched and begun, a changed sheet reading: another run.
    again = not (run.dry_run and run.status == "pending" and not run.total_rows)
    source = SourceDocument(
        run.source_file_id,
        run.source_checksum_sha256,
        delimiter=run.source_delimiter,
    )
    if run.original_file_id is not None and run.sheet:
        data = isolated.convert(
            _bytes(at, run.original_file_id),
            sheet=run.sheet,
            heading_row=run.heading_row,
            text_columns=_text_headings(kind, mapping),
            decimal_sign=Formats(
                (run.formats or {}).get("date", "iso"),
                (run.formats or {}).get("decimal", "point"),
            ).decimal_sign,
            max_rows=_most_rows(at, kind),
        ).csv
        if data != _bytes(at, run.source_file_id):
            source = _store(at, f"{run.file_name or 'file'}.csv", "text/csv", data)
            again = True
    if again:
        original = (
            SourceDocument(
                run.original_file_id,
                run.original_checksum_sha256 or "",
                sent_checksum_sha256=run.sent_checksum_sha256,
            )
            if run.original_file_id
            else None
        )
        # a joined file's row places stay with the run that replaces this one
        stored = at.db.get(ImportRun, run.id)
        replaced = create_dry_run(
            at.db,
            at.caller,
            kind=run.kind,
            source=source,
            mapping=mapping,
            mode=ImportMode(run.mode),
            sheet=run.sheet,
            file_name=run.file_name,
            formats=run.formats,
            choices=run.choices,
            choices_written=True,
            heading_row=run.heading_row,
            protective_apostrophe=protective,
            original=original,
            row_places=None if stored is None else stored.row_places,
        )
        if run.status in ("pending", "running", "dry_run_ready"):
            cancel(at, run.id)
        run_id = replaced.id
    else:
        set_mapping(
            at.db,
            at.caller,
            run_id=run_id,
            mapping=mapping,
            protective_apostrophe=protective,
        )
    remember(
        at.db,
        at.tenant_id,
        kind.code,
        found.headings,
        mapping=mapping.pairs,
        heading_row=run.heading_row,
        formats=run.formats,
        by=str(at.caller.person_id),
    )
    _start(at, run_id)
    return Begun(run_id, match=False)


def clocked_rules(at: Person, kind: str) -> tuple[ScheduledRule, ...]:
    """The scheduled rules that would act on what a load of this kind makes;
    none for daily work, which they reach as if typed."""
    found = get_kind(kind)
    if found.daily:
        return ()
    return scheduled_rules(at.db, at.tenant_id, found.makes)


def readable_rules(
    at: Person, rules: Sequence[ScheduledRule]
) -> tuple[ScheduledRule, ...]:
    """Those whose name this person may read: a name can say what isn't theirs,
    so it takes the record kind's read right or the automations'."""
    if not rules:
        return ()
    rights: dict[UUID, set[str]] = {}
    for rule in rules:
        found = kind_named(rule.record_kind)
        asked = (rule.right, found[0].read if found else "")
        rights[rule.id] = {right for right in asked if right}
    held = held_rights(at.db, at.caller, set().union(*rights.values()))
    return tuple(rule for rule in rules if rights[rule.id] & held)


def rules_key(rules: Sequence[ScheduledRule]) -> str:
    """What the tick says was read: a rule switched on since asks again."""
    return ",".join(sorted(str(rule.id) for rule in rules))


def import_checked(
    at: Person, run_id: UUID, rules_seen: str = "", leave_out: int = 0
) -> UUID:
    run = get_run(at.db, at.caller, run_id=run_id)
    named = clocked_rules(at, run.kind)
    if named and rules_seen != rules_key(named):
        raise Refused(
            "Scheduled automations can act on these records. Read them and "
            "tick to go on.",
            "rules_seen",
        )
    made = promote(
        at.db,
        at.caller,
        run_id=run_id,
        source=SourceDocument(
            run.source_file_id,
            run.source_checksum_sha256,
            delimiter=run.source_delimiter,
        ),
        leave_out=leave_out,
    )
    _start(at, made.run.id)
    return made.run.id


def cancel(at: Person, run_id: UUID) -> None:
    request_cancel(at.db, at.caller, run_id=run_id)
    audit(at, CANCELLED, run_id)


def start_again(at: Person, run_id: UUID) -> None:
    """Queue the work of a run that shows no progress once more."""
    run = get_run(at.db, at.caller, run_id=run_id)
    if run.status not in ("pending", "running"):
        raise Refused("This import is not waiting.")
    require_rights(at.db, at.caller, (get_kind(run.kind).permission,))
    _start(at, run_id)


def may_leave_out(at: Person, run_id: UUID) -> int:
    """How many refused documents this checked file may leave out; 0: none."""
    run = at.db.get(ImportRun, run_id)
    if run is None or run.tenant_id != at.tenant_id:
        return 0
    return refused_documents(at.db, run, get_kind(run.kind))


def left_out(at: Person, run_id: UUID) -> list[dict[str, str]]:
    """The refused documents of a run by name, each with its first reason as
    this reader may read it. Those of the first 200 refused rows:
    ``left_out_more`` counts the others."""
    names = {
        row.row_number: str((row.result or {}).get("left_out", ""))
        for row in at.db.scalars(
            select(ImportRunRow)
            .where(
                ImportRunRow.tenant_id == at.tenant_id,
                ImportRunRow.run_id == run_id,
                ImportRunRow.status == RowStatus.ERROR,
            )
            .order_by(ImportRunRow.row_number)
            .limit(200)
        )
    }
    found: dict[str, str] = {}
    page = get_run_rows(
        at.db, at.caller, run_id=run_id, outcome=RowStatus.ERROR, limit=200
    )
    for row in page.rows:
        if name := names.get(row.row_number):
            found.setdefault(name, row.error_message or row.error_code or "")
    return [{"name": name, "why": why} for name, why in found.items()]


def left_out_more(at: Person, run_id: UUID, named: int) -> int:
    """How many refused documents ``left_out`` does not name."""
    results = at.db.scalars(
        select(ImportRunRow.result).where(
            ImportRunRow.tenant_id == at.tenant_id,
            ImportRunRow.run_id == run_id,
            ImportRunRow.status == RowStatus.ERROR,
        )
    )
    names = {str((one or {}).get("left_out", "")) for one in results}
    return max(len(names - {""}) - named, 0)


def split_in_file(at: Person, run_id: UUID) -> tuple[str, ...]:
    """The numbers that keep a checked file from leaving documents out."""
    run = at.db.get(ImportRun, run_id)
    if run is None or run.tenant_id != at.tenant_id or not run.dry_run:
        return ()
    return tuple(number for number in split_numbers(at.db, run) if number)


def undo_state(at: Person, run_id: UUID) -> tuple[bool, str]:
    """(whether it was undone, what to say of it) for the run's page."""
    run = at.db.get(ImportRun, run_id)
    if run is None or run.tenant_id != at.tenant_id or run.undone_at is None:
        return False, ""
    return True, f"{run.taken_back} taken back, {run.left_in_place} left in place"


def undo_preview(at: Person, run_id: UUID) -> UndoPreview:
    return preview(at.db, at.caller, run_id=run_id)


def undo_run(
    at: Person, run_id: UUID, expected: int, reason: str, rest: bool = False
) -> None:
    """One press: the run's own worker carries it out and writes the history."""
    ask_undo(
        at.db,
        at.caller,
        run_id=run_id,
        expected=expected,
        start=lambda: at.host.start(at.db, at.tenant_id, run_id),
        reason=reason,
        rest=rest,
    )


def undo_more(at: Person, run_id: UUID) -> tuple[bool, str]:
    """(something may still be taken back, why the last asking was dropped)."""
    run = at.db.get(ImportRun, run_id)
    if run is None or run.tenant_id != at.tenant_id:
        return False, ""
    more = run.undone_at is None or bool(run.left_in_place)
    mine = run.undo_asked_by == str(at.caller.person_id)
    return more, (run.undo_said or "") if mine else ""


def undo_open(at: Person, run_id: UUID) -> tuple[bool, bool]:
    """(asked and not yet carried out, the days to ask have passed)."""
    run = at.db.get(ImportRun, run_id)
    if run is None or run.tenant_id != at.tenant_id:
        return False, False
    if run.undo_asked_at is not None:
        return True, False
    until = last_moment(at.db, run)
    return False, until is not None and datetime.now(UTC) > until


def left_by_undo(at: Person, run_id: UUID) -> list[dict[str, object]]:
    """The rows a take-back left and why, for the person who pressed."""
    run = at.db.get(ImportRun, run_id)
    if (
        run is None
        or run.tenant_id != at.tenant_id
        or run.undone_at is None
        or run.undone_by != str(at.caller.person_id)
    ):
        return []
    rows = at.db.scalars(
        select(ImportRunRow)
        .where(
            ImportRunRow.tenant_id == at.tenant_id,
            ImportRunRow.run_id == run_id,
            ImportRunRow.taken_back.is_(False),
        )
        .order_by(ImportRunRow.row_number)
        .limit(200)
    )
    return [
        {"row": row.source_row or row.row_number, "why": row.left_why or ""}
        for row in rows
    ]


# -- files a person takes away -------------------------------------------------


def template(at: Person, kind_code: str, file_format: str) -> bytes:
    """The headings of a kind's file: the fields this person may write."""
    kind = usable_kind(at, kind_code)
    held = held_rights(
        at.db,
        at.caller,
        [f.write_permission for f in kind.fields.fields if f.write_permission],
    )
    return template_bytes(
        [
            TemplateColumn(field.heading)
            for field in kind.fields.fields
            if field.write_permission is None or field.write_permission in held
        ],
        file_format=file_format,
    )


def may_take_rejected(at: Person, run: ImportRunView) -> bool:
    """The file's cells go to the person who sent it, or one who sees all."""
    if run.files_released_at is not None or not run.failed_rows:
        return False
    if run.created_by == str(at.caller.person_id):
        return True
    return SEE_ALL_PERMISSION in held_rights(at.db, at.caller, [SEE_ALL_PERMISSION])


def rejected_rows(at: Person, run_id: UUID) -> ExportResult:
    """The refused rows as they were in the file, each with its reason, through
    the export gate, which writes the audit line."""
    run = get_run(at.db, at.caller, run_id=run_id)
    if not may_take_rejected(at, run):
        raise ImportRefused("right_missing", "no rejected rows to take")
    kind = get_kind(run.kind)
    data = _bytes(at, run.source_file_id)
    delimiter, _ = headings_of(data, heading_row=run.heading_row)
    headings, rows, numbers = _decode_csv_rows(
        data,
        delimiter=delimiter,
        heading_row=run.heading_row,
        max_rows=1_000_000,
        encoding="utf-8",
    )
    lines: dict[int, str] = {}
    offset = 0
    while True:
        page = get_run_rows(
            at.db,
            at.caller,
            run_id=run_id,
            outcome=RowStatus.ERROR,
            limit=200,
            offset=offset,
        )
        for outcome in page.rows:
            number = outcome.source_row
            if number is not None:
                lines[number] = outcome.error_message or outcome.error_code or ""
        offset += len(page.rows)
        if not page.rows or offset >= page.total:
            break
    # A column is what the kind's field says it is. One matched to no field is
    # private: nobody said otherwise. Private cells go to the sender alone.
    fields = {f.name: f for f in kind.fields.fields}
    matched = {str(source): str(name) for name, source in run.column_mapping or []}
    mine = sent_by_me(at, run)
    taken: list[str] = []
    said: list[SourceColumn] = []
    for index, heading in enumerate(headings):
        if not heading:
            continue
        spec = fields.get(matched.get(heading, ""))
        private = spec is None or spec.private
        if private and not mine:
            continue
        taken.append(heading)
        name = spec.name if spec else f"unmatched_{index + 1}"
        said.append(SourceColumn(name, label=heading, private=private))
    said.append(SourceColumn("reason", label="Reason"))
    kept = [
        [*(row.get(h, "") for h in taken), lines[number]]
        for row, number in zip(rows, numbers, strict=True)
        if number in lines
    ]
    ctx = ListContext(
        db=at.db,
        tenant_id=at.tenant_id,
        actor=None,
        actor_id=str(at.caller.person_id),
        now=datetime.now(UTC),
        permissions=held_rights(at.db, at.caller, [kind.permission]),
        audience=STAFF,
    )
    return export_csv_sections(
        ctx,
        [CsvSection(tuple(said), kept)],
        code="imports.rejected",
        read=kind.permission,
        permission=kind.permission,
        filename="rejected-rows.csv",
        delimiter=",",
        bom=True,
    )


def sent_by_me(at: Person, run: ImportRunView) -> bool:
    return run.created_by == str(at.caller.person_id)


__all__ = [
    "AUDIT_ACTIONS",
    "Begun",
    "Columns",
    "Person",
    "Refused",
    "Upload",
    "audit",
    "begin",
    "cancel",
    "columns",
    "default_formats",
    "import_checked",
    "left_by_undo",
    "left_out",
    "left_out_more",
    "match",
    "may_leave_out",
    "may_take_rejected",
    "rejected_rows",
    "split_in_file",
    "start_again",
    "starter_of",
    "template",
    "undo_more",
    "undo_open",
    "undo_preview",
    "undo_run",
    "undo_state",
    "usable_kind",
    "usable_kinds",
]
