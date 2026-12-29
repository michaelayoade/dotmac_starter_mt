"""The import run: trial, promotion, the two apply modes and cancelling.

Every entry point takes an `ImportCaller` and checks tenant, kind right, field
rights and run ownership before it does anything; processing also checks that
the person who started the run still has the rights.

No function here commits or rolls back. `run_atomic_apply` sequences the
transactions of an all-or-nothing import, but each one is opened and committed
by the caller's own boundary.

A trial never holds a writer: it is given `kind.checking()`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.list_export import original_cell
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import SettingSpec, resolve_strict
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, SessionTransaction

from dotmac_imports.access import (
    ImportCaller,
    caller_audience,
    is_read_only,
    kind_rights,
    require_rights,
    require_run,
    starter_of,
)
from dotmac_imports.contracts import (
    DEFAULT_MAX_ROWS,
    FORBIDDEN_STATUSES,
    MAX_SAFE_ERROR_MESSAGE,
    TERMINAL_STATUSES,
    CancelRefused,
    ChoiceRefused,
    ColumnMapping,
    EarlierImport,
    FieldSpec,
    FileBeingApplied,
    ImportIssue,
    ImportMode,
    ImportRefused,
    ImportRunNotFound,
    ImportRunView,
    InvalidRunState,
    PromotionRefused,
    RowStatus,
    RunProgress,
    RunStatus,
    RunTakenOver,
    SourceDocument,
    SourceLayout,
    SourceMismatch,
    WriterCommitted,
    normalize_column,
)
from dotmac_imports.definitions import for_tenant
from dotmac_imports.kinds import (
    CheckingKind,
    ImportKind,
    ImportRecord,
    KindContext,
    get_kind,
)
from dotmac_imports.linked import Records
from dotmac_imports.models import (
    ImportCancelRequest,
    ImportPartition,
    ImportRun,
    ImportRunRow,
)
from dotmac_imports.reading import (
    RIGHT_REMOVED_CODE,
    earlier_of,
    find_run,
    get_run,
    get_run_outcomes,
    kind_of,
    view_of,
)
from dotmac_imports.records import (
    StillHeld,
    Verdict,
    discarded,
    group,
    held_transaction,
    identity_digest,
    in_write_order,
    judge,
    nested,
    place_of,
    readable,
    record_outcome,
    refused_documents,
    repeated_records,
    require_issues,
    said_place,
    save_record,
    take_locks,
    trial_refusals,
    write_record,
)
from dotmac_imports.settings import ATOMIC_MAX_ROWS, GOOD_ROWS_MAX_ROWS
from dotmac_imports.stored import read_again, reload
from dotmac_imports.tabular import (
    MAX_HEADING_ROW,
    RowCeilingExceeded,
    _decode_mapped,
    unused_columns,
)
from dotmac_imports.values import (
    Formats,
    ValueRefused,
    formats_of,
    parse_value,
    read_row,
)

# Ported from Sub's `_CHUNK_COMMIT`. One call processes about this many rows
# (never part of a record); the caller then commits the domain effects and their
# ledger outcomes together.
DEFAULT_CHUNK_SIZE: int = 200
DEFAULT_ATTEMPTS: int = 3
_DEADLOCK_STATES = frozenset({"40P01", "40001"})
# The server went away: the attempt is not an answer about the file.
_LOST_STATES = frozenset({"57P01", "57P02", "57P03"})

#: Opens one transaction bound to the caller's tenant and commits it on exit.
Transaction = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class Promotion:
    """The apply run, and what to warn about: whether the file was loaded before
    and the earlier imports of it that this person may open."""

    run: ImportRunView
    earlier: tuple[EarlierImport, ...]
    loaded_before: bool


def create_dry_run(
    db: Session,
    caller: ImportCaller,
    *,
    kind: str,
    source: SourceDocument,
    mapping: ColumnMapping,
    mode: ImportMode = ImportMode.ALL_OR_NOTHING,
    destination: str = "",
    sheet: str = "",
    file_name: str | None = None,
    formats: dict[str, str] | None = None,
    choices: Mapping[str, str] | None = None,
    heading_row: int = 1,
    protective_apostrophe: bool | None = None,
    original: SourceDocument | None = None,
    choices_written: bool = False,
    awaiting_match: bool = False,
    row_places: Sequence[Sequence[object]] | None = None,
) -> ImportRunView:
    """Record a pending trial over a stored document and fix its mode.

    There is deliberately no `dry_run=False` parameter. An apply run can only
    be created by promoting a completed validation (ADR-0025 section 2).
    """
    declared = for_tenant(db, caller.tenant_id, get_kind(kind))
    require_rights(db, caller, kind_rights(declared, mapping.fields))
    _require_mode(declared, mode)
    unknown = mapping.fields - declared.fields.names
    if unknown:
        raise InvalidRunState(f"{kind} declares no field {sorted(unknown)}")
    if not 1 <= heading_row <= MAX_HEADING_ROW:
        raise InvalidRunState(f"the headings are in row 1 to {MAX_HEADING_ROW}")
    try:
        written = formats_of(formats)
    except ValueError as exc:
        raise InvalidRunState(str(exc)) from None
    chosen, destination = read_choices(
        db,
        caller.tenant_id,
        declared,
        choices or {},
        # Choices taken from an earlier run are already in their written form.
        Formats() if choices_written else written,
        destination=destination,
    )
    run = ImportRun(
        tenant_id=caller.tenant_id,
        kind=declared.code,
        status=RunStatus.PENDING,
        dry_run=True,
        source_run_id=None,
        source_file_id=source.file_id,
        source_checksum_sha256=source.checksum_sha256,
        source_layout=source.layout,
        source_delimiter=source.delimiter,
        source_encoding=source.encoding,
        column_mapping=[list(pair) for pair in mapping.pairs],
        mode=ImportMode(mode),
        destination=destination,
        sheet=sheet,
        file_name=file_name,
        formats=formats,
        choices=chosen or None,
        heading_row=heading_row,
        protective_apostrophe=protective_apostrophe,
        original_file_id=original.file_id if original else None,
        original_checksum_sha256=original.checksum_sha256 if original else None,
        sent_checksum_sha256=original.sent_checksum_sha256 if original else None,
        audience=caller_audience(db, caller),
        awaiting_match=awaiting_match,
        row_places=None if row_places is None else [list(p) for p in row_places],
        created_by=str(caller.person_id),
    )
    db.add(run)
    db.flush()
    return view_of(db, caller, run, declared)


def read_choices(
    db: Session,
    tenant_id: UUID,
    kind: ImportKind,
    given: Mapping[str, str],
    formats: Formats,
    *,
    destination: str = "",
) -> tuple[dict[str, str], str]:
    """What was chosen for the whole file, in its written form, and the run's
    destination. A value outside what the organisation may choose is refused."""
    declared = {choice.name: choice for choice in kind.choices}
    unknown = sorted(set(given) - set(declared))
    if unknown:
        raise ChoiceRefused(unknown[0], "this kind of import asks for no such thing")
    chosen: dict[str, str] = {}
    for name, choice in declared.items():
        text = str(given.get(name, "")).strip()
        if not text:
            if choice.required:
                raise ChoiceRefused(name, f"{choice.label} is required")
            continue
        if choice.options is not None:
            if text not in {value for value, _ in choice.options(db, tenant_id)} or (
                choice.value_type == "choice"
                and normalize_column(text) in FORBIDDEN_STATUSES
            ):
                raise ChoiceRefused(name, f"{choice.label}: not one that may be chosen")
        else:
            try:
                spec = FieldSpec(name, value_type=choice.value_type)
                text = parse_value(spec, text, formats)
            except ValueRefused as refused:
                raise ChoiceRefused(
                    name, f"{choice.label}: {refused.message}"
                ) from None
        chosen[name] = text
        if choice.destination:
            if destination and destination != text:
                raise ChoiceRefused(name, "the destination is said twice")
            destination = text
    return chosen, destination


def records_of(
    db: Session,
    caller: ImportCaller,
    run: ImportRun,
    kind: CheckingKind,
    rows: Sequence[Mapping[str, str]],
    source_rows: Sequence[int] = (),
    *,
    first_number: int = 1,
) -> tuple[ImportRecord, ...]:
    """The run's rows as records, every typed cell read in the run's formats."""
    formats = formats_of(run.formats)
    unmark = bool(run.protective_apostrophe)
    linked = Records(db, caller, run.audience, kind.code.partition(".")[0])

    def read(
        row: Mapping[str, str], number: int
    ) -> tuple[dict[str, str], tuple[ImportIssue, ...]]:
        if unmark:
            row = {name: str(original_cell(value)) for name, value in row.items()}
        return read_row(kind.fields, row, formats, number=number, find=linked.key)

    return group(
        kind.record_key,
        rows,
        first_number=first_number,
        source_rows=source_rows,
        read=read,
        one_record=kind.one_record,
    )


def validate_next_chunk(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    data: bytes,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> RunProgress:
    """Judge one durable chunk of a trial without holding a writer.

    Re-delivery of a finished trial returns its final checkpoint.
    """
    from dotmac_imports.partitioning import require_unpartitioned

    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=True):
        return _progress(run)
    if run.status in TERMINAL_STATUSES or run.status == RunStatus.DRY_RUN_READY:
        return _progress(run)
    if not _may_continue(db, run, kind):
        return _progress(run)
    require_unpartitioned(db, run)
    read = _rows_within_limit(db, run, data=data, kind=kind)
    if read is None:
        return _progress(run)
    rows, source_rows = read

    checking = kind.checking()
    context = _context(db, run)
    records = records_of(db, caller, run, checking, rows, source_rows)
    pending = _pending(db, run, records)
    if pending is None:
        return _progress(run)
    if _cancel_requested(db, run):
        _end(run, RunStatus.CANCELLED)
        db.flush()
        return _progress(run)
    first_group = not run.total_rows
    _start(run)
    batch, rest = _take(pending, chunk_size)
    issues, judged = judge_trial(
        checking, context, records, batch, whole_file=first_group
    )
    if issues:
        _end(run, RunStatus.FAILED, _at_source_row(issues[0], records))
        db.flush()
        return _progress(run)
    for record, verdict, identity in judged:
        record_outcome(db, run, checking, record, verdict, identity=identity)
        _count(run, record, verdict)
    db.flush()
    if _cancel_requested(db, run):
        _end(run, RunStatus.CANCELLED)
    elif not rest:
        _end(run, RunStatus.DRY_RUN_READY)
    db.flush()
    return _progress(run)


def file_issues(
    checking: CheckingKind,
    context: KindContext,
    records: Sequence[ImportRecord],
) -> tuple[ImportIssue, ...]:
    """What only the whole file shows: the kind's own check, and each total said
    for the file against the sum of its lines. A total is judged once every row
    was read, so that a refused row is reported as that row."""
    issues: tuple[ImportIssue, ...] = ()
    if checking.check_file is not None:
        issues = tuple(checking.check_file(context, readable(records)))
    if any(record.issues for record in records):
        return issues
    for choice in checking.totals:
        said = context.choices.get(choice.name)
        if not said:
            continue
        total = sum(
            (
                Decimal(row.get(str(choice.total_of)) or "0")
                for record in records
                for row in record.rows
            ),
            Decimal(0),
        )
        if total != Decimal(said):
            issues += (
                ImportIssue(
                    "total_differs",
                    f"{choice.label}: the lines do not add up to it",
                ),
            )
    return issues


def judge_trial(
    checking: CheckingKind,
    context: KindContext,
    records: Sequence[ImportRecord],
    batch: Sequence[ImportRecord],
    *,
    whole_file: bool,
) -> tuple[tuple[ImportIssue, ...], list[tuple[ImportRecord, Verdict, str | None]]]:
    """A trial's verdicts. Everything the kind's code wrote is thrown away."""
    db = context.db
    judged: list[tuple[ImportRecord, Verdict, str | None]] = []
    with held_transaction(db) as still_held, discarded(db) as savepoint:
        if whole_file and checking.needs_whole_file:
            issues = file_issues(checking, context, records)
            require_issues(issues)
            if issues:
                return issues, judged
        repeated = repeated_records(checking, records)
        for record in batch:
            verdict = judge(checking, context, record, repeated)
            identity = None
            if not record.issues:
                identity = identity_digest(checking.identity(record))
            # said in the trial only: what it wrote to work it out is thrown away
            if verdict.status is RowStatus.OK and checking.tells is not None:
                if said := checking.tells(context, record):
                    verdict = Verdict(RowStatus.OK, (ImportIssue("will", said),))
            still_held(savepoint)
            judged.append((record, verdict, identity))
    return (), judged


def promote(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    source: SourceDocument,
    leave_out: int = 0,
) -> Promotion:
    """Create the one apply run of a finished trial, and claim its file.

    ``leave_out``: the person ticked to leave this many refused documents out;
    it must be the number the check refused."""
    validated = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, validated)
    require_run(db, caller, validated, kind)
    if _cancel_requested(db, validated):
        raise PromotionRefused(f"run {run_id} was asked to stop; it is not imported")
    if not validated.dry_run or validated.status != RunStatus.DRY_RUN_READY:
        raise PromotionRefused(
            f"run {run_id} is {validated.status!r}; only a validated dry run "
            f"({RunStatus.DRY_RUN_READY}) can be applied"
        )
    _require_starter(db, caller, validated, kind)
    _require_mode(kind, ImportMode(validated.mode))
    if validated.mode == ImportMode.ALL_OR_NOTHING:
        if validated.failed_rows and not (
            leave_out and leave_out == refused_documents(db, validated, kind)
        ):
            raise PromotionRefused(
                f"run {run_id} has {validated.failed_rows} failed row(s); correct "
                "the source and validate again rather than applying a known-bad "
                "document"
            )
        if _partition_count(db, validated):
            raise PromotionRefused("an all-or-nothing import is not made in parts")
    limit = _row_limit(db, validated)
    if validated.total_rows > limit:
        raise PromotionRefused(_over_limit(limit, validated))
    _require_same_source(validated, source)
    if validated.files_released_at is not None:
        raise PromotionRefused(f"run {run_id}: its file is no longer kept")
    try:
        read_choices(
            db,
            caller.tenant_id,
            kind,
            validated.choices or {},
            Formats(),  # stored in the written form
        )
    except ChoiceRefused as refused:
        raise PromotionRefused(refused.message) from None

    already = db.execute(
        select(ImportRun.id).where(
            ImportRun.tenant_id == caller.tenant_id,
            ImportRun.source_run_id == run_id,
        )
    ).scalar_one_or_none()
    if already is not None:
        raise PromotionRefused(f"run {run_id} was already applied")

    applied = ImportRun(
        tenant_id=validated.tenant_id,
        kind=validated.kind,
        status=RunStatus.PENDING,
        dry_run=False,
        source_run_id=validated.id,
        source_file_id=validated.source_file_id,
        source_checksum_sha256=validated.source_checksum_sha256,
        source_layout=validated.source_layout,
        source_delimiter=validated.source_delimiter,
        source_encoding=validated.source_encoding,
        column_mapping=validated.column_mapping,
        mode=validated.mode,
        destination=validated.destination,
        sheet=validated.sheet,
        file_name=validated.file_name,
        formats=validated.formats,
        choices=validated.choices,
        heading_row=validated.heading_row,
        row_places=validated.row_places,
        unused_columns=validated.unused_columns,
        original_file_id=validated.original_file_id,
        original_checksum_sha256=validated.original_checksum_sha256,
        sent_checksum_sha256=validated.sent_checksum_sha256,
        protective_apostrophe=validated.protective_apostrophe,
        file_claimed=True,
        audience=validated.audience,
        created_by=str(caller.person_id),
    )
    try:
        with conflict_savepoint(db):
            db.add(applied)
            db.flush()
    except IntegrityError as exc:
        if "uq_import_runs_file_claim" not in str(exc.orig) and (
            "source_checksum_sha256" not in str(exc.orig)
        ):
            raise PromotionRefused(f"run {run_id} was already applied") from None
        raise FileBeingApplied(_BEING_APPLIED) from None
    # If validation used the partition ledger, applying must use the exact same
    # immutable stored artifacts rather than repartitioning the source.
    from dotmac_imports.partitioning import clone_partition_plan

    clone_partition_plan(db, source_run=validated, target_run=applied)
    warning = earlier_of(db, caller, applied, kind)
    return Promotion(
        view_of(db, caller, applied, kind), warning.earlier, warning.loaded_before
    )


def apply_next_chunk(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    data: bytes,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> RunProgress:
    """Save the next group of records of a good-rows import.

    Each record is saved whole or not at all, with its row outcomes, in the
    caller's transaction. The row limit was decided at `promote`.
    """
    from dotmac_imports.partitioning import require_unpartitioned

    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=False):
        return _progress(run)
    if run.mode != ImportMode.GOOD_ROWS:
        raise InvalidRunState(
            f"run {run.id} is all or nothing; it is applied by run_atomic_apply"
        )
    if run.status in TERMINAL_STATUSES:
        return _progress(run)
    if not _may_continue(db, run, kind):
        return _progress(run)
    require_unpartitioned(db, run)
    _require_source_run(run)
    rows, source_rows = _rows_from_verified_bytes(run, data=data, kind=kind)
    checking = kind.checking()
    context = _context(db, run)
    records = records_of(db, caller, run, checking, rows, source_rows)
    pending = _pending(db, run, records)
    if pending is None:
        return _progress(run)
    if _cancel_requested(db, run) and pending:
        _end(run, RunStatus.CANCELLED)
        db.flush()
        return _progress(run)
    _claim_file(db, run)
    first_group = not run.total_rows
    _start(run)
    with held_transaction(db) as still_held:
        if first_group and checking.needs_whole_file:
            with discarded(db):
                issues = file_issues(checking, context, records)
            require_issues(issues)
            if issues:
                _end(run, RunStatus.FAILED, _at_source_row(issues[0], records))
                db.flush()
                return _progress(run)
        batch, rest = _take(in_write_order(checking, pending), chunk_size)
        repeated = repeated_records(checking, records)
        refusals = trial_refusals(db, run, batch)
        with nested(db):
            # A record the trial refused is not written, so nothing is locked for it.
            take_locks(
                kind, context, [r for r in batch if r.row_numbers[0] not in refusals]
            )
            for record in batch:
                verdict, result, identity = save_record(
                    kind,
                    context,
                    record,
                    repeated,
                    still_held,
                    refusals.get(record.row_numbers[0]),
                )
                record_outcome(db, run, checking, record, verdict, result, identity)
                _count(run, record, verdict)
            db.flush()
    if not rest:
        _end(run, _completion(run))
    elif _cancel_requested(db, run):
        _end(run, RunStatus.CANCELLED)
    db.flush()
    return _progress(run)


# ── all or nothing ──────────────────────────────────────────────────────────


class _Refused(Exception):
    def __init__(self, issue: ImportIssue, record: ImportRecord | None) -> None:
        self.issue = issue
        self.record = record


def start_atomic_apply(
    db: Session, caller: ImportCaller, *, run_id: UUID
) -> tuple[RunProgress, UUID | None]:
    """Take an all-or-nothing apply run over, to be committed before the work.

    Returns the worker's token, or None when there is nothing to do.
    """
    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=False):
        return _progress(run), None
    if run.mode != ImportMode.ALL_OR_NOTHING:
        raise InvalidRunState(f"run {run.id} is not an all-or-nothing import")
    if run.status in TERMINAL_STATUSES or not _may_continue(db, run, kind):
        return _progress(run), None
    _require_source_run(run)
    _claim_file(db, run)
    _start(run)
    run.worker_token = uuid4()
    db.flush()
    return _progress(run), run.worker_token


def apply_atomic(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    data: bytes,
    token: UUID,
) -> RunProgress:
    """Save the whole file, or nothing, inside one savepoint.

    A refusal undoes everything and then records the run as failed with the
    row, field and reason. The caller commits either way. Any other exception
    must roll the caller's transaction back.
    """
    from dotmac_imports.partitioning import require_unpartitioned

    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=False):
        return _progress(run)
    if run.status in TERMINAL_STATUSES:
        return _progress(run)
    if run.status != RunStatus.RUNNING or run.worker_token != token:
        raise RunTakenOver(f"run {run.id} is no longer this worker's")
    require_unpartitioned(db, run)
    rows, source_rows = _rows_from_verified_bytes(run, data=data, kind=kind)
    checking = kind.checking()
    context = _context(db, run)
    records = records_of(db, caller, run, checking, rows, source_rows)
    if _pending(db, run, records) != records:
        # An all-or-nothing run has no saved row before it is finished.
        _end(run, RunStatus.FAILED, _PARTLY_SAVED)
        db.flush()
        return _progress(run)
    refused: _Refused | None = None
    with held_transaction(db) as still_held:
        try:
            with nested(db) as savepoint:
                _save_file(
                    db, caller, run, kind, context, records, savepoint, still_held
                )
        except _Refused as exc:
            refused = exc
    if refused is None:
        _end(run, _completion(run))
    else:
        refused_record = refused.record
        issue = refused.issue
        # A record's issue naming no row of its record is shown at the first one.
        if refused_record is not None and issue.row not in refused_record.row_numbers:
            issue = replace(issue, row=refused_record.row_numbers[0])
        _end(run, RunStatus.FAILED, _at_source_row(issue, records))
        run.total_rows = len(rows)
        run.ok_rows = run.skipped_rows = 0
        run.failed_rows = 0
        if refused_record is not None:
            run.failed_rows = len(refused_record.rows)
            record_outcome(
                db,
                run,
                checking,
                refused_record,
                Verdict(RowStatus.ERROR, (refused.issue,)),
            )
    db.flush()
    return _progress(run)


def _save_file(
    db: Session,
    caller: ImportCaller,
    run: ImportRun,
    kind: ImportKind,
    context: KindContext,
    records: Sequence[ImportRecord],
    savepoint: SessionTransaction,
    still_held: StillHeld,
) -> None:
    """Every record of an all-or-nothing import, under the file's one savepoint."""
    checking = kind.checking()
    # only a promote with the tick starts after a check that refused documents
    left = trial_refusals(db, run, records) if checking.leaves_out else {}
    take_locks(kind, context, [r for r in records if r.row_numbers[0] not in left])
    if checking.needs_whole_file:
        issues = file_issues(checking, context, records)
        require_issues(issues)
        if issues:
            raise _Refused(issues[0], None)
    repeated = repeated_records(checking, records)
    for record in in_write_order(checking, records):
        if (refusal := left.get(record.row_numbers[0])) is not None:
            verdict = Verdict(RowStatus.ERROR, (refusal,))
            record_outcome(db, run, checking, record, verdict)
            _count(run, record, verdict)
            continue
        try:
            verdict = judge(checking, context, record, repeated)
            result = None
            if verdict.status is RowStatus.OK:
                verdict, result = write_record(kind, context, record)
            if verdict.status is RowStatus.ERROR:
                # Before `still_held`: after a refused statement the database
                # answers nothing until the savepoint is rolled back.
                raise _Refused(verdict.issues[0], record)
            identity = identity_digest(checking.identity(record))
            still_held(savepoint)
        except _Refused:
            raise
        except Exception as exc:
            # So that the failure report can name the row.
            setattr(exc, _ROW_ATTRIBUTE, (record.source_rows or record.row_numbers)[0])
            raise
        record_outcome(db, run, checking, record, verdict, result, identity)
        _count(run, record, verdict)
    # Rights may have been taken away while the file was saved.
    lapsed = not _starter_holds(db, caller, run, kind)
    if not lapsed or starter_of(run) != caller.person_id:
        require_run(db, caller, run, kind)
    if lapsed:
        raise _Refused(_RIGHT_REMOVED, None)
    db.flush()


def _fail_atomic_apply(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    token: UUID | None,
    issue: ImportIssue,
) -> bool:
    """Record, in a new transaction, that this worker's attempt failed.

    Does nothing, and returns False, unless the run is an all-or-nothing import
    still as this worker left it. No right is asked: the worker reports its own
    failure.
    """
    if token is None:
        return False
    run = _locked_run(db, caller, run_id)
    if (
        run.dry_run
        or run.mode != ImportMode.ALL_OR_NOTHING
        or run.status != RunStatus.RUNNING
        or run.worker_token != token
    ):
        return False
    _end(run, RunStatus.FAILED, issue)
    db.flush()
    return True


def run_atomic_apply(
    transaction: Transaction,
    caller: ImportCaller,
    *,
    run_id: UUID,
    data: bytes,
    attempts: int = DEFAULT_ATTEMPTS,
) -> RunProgress:
    """The all-or-nothing apply, with its transactions.

    On a deadlock the whole transaction is tried again, `attempts` times in
    all. A lost connection and a refused caller are raised and not recorded, so
    another attempt can take over. Any other failure is recorded in a new
    transaction and raised.
    """
    if attempts < 1:
        raise ValueError("attempts must be positive")
    with transaction() as db:
        progress, token = start_atomic_apply(db, caller, run_id=run_id)
    if token is None:
        return progress
    attempt = 0
    while True:
        attempt += 1
        try:
            with transaction() as db:
                progress = apply_atomic(
                    db, caller, run_id=run_id, data=data, token=token
                )
            return progress
        except (RunTakenOver, ImportRefused):
            raise
        except Exception as exc:
            if _connection_lost(exc):
                raise
            deadlock = _is_deadlock(exc)
            if deadlock and attempt < attempts:
                continue
            with transaction() as db:
                _fail_atomic_apply(
                    db,
                    caller,
                    run_id=run_id,
                    token=token,
                    issue=_failure_issue(exc, deadlock),
                )
            raise


def _is_deadlock(exc: BaseException) -> bool:
    return (
        isinstance(exc, DBAPIError)
        and getattr(exc.orig, "sqlstate", None) in _DEADLOCK_STATES
    )


def _connection_lost(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, DBAPIError):
            state = str(getattr(exc.orig, "sqlstate", None) or "")
            if (
                exc.connection_invalidated
                or state.startswith("08")
                or state in _LOST_STATES
            ):
                return True
        exc = exc.__cause__ or exc.__context__
    return False


def _failure_issue(exc: BaseException, deadlock: bool) -> ImportIssue:
    """A safe classification. Exception text is never stored."""
    row = getattr(exc, _ROW_ATTRIBUTE, None)
    if deadlock:
        return ImportIssue("deadlock", "other work kept holding the same records")
    if isinstance(exc, WriterCommitted):
        return ImportIssue(
            "writer_committed", "the import broke its transaction", row=row
        )
    return ImportIssue(
        "unexpected_error", "the import stopped on an unexpected error", row=row
    )


# ── cancelling ──────────────────────────────────────────────────────────────


def request_cancel(db: Session, caller: ImportCaller, *, run_id: UUID) -> RunProgress:
    """Ask a run to stop.

    A trial or a waiting run is cancelled. For a trial this waits for the group
    being checked, which is short, so a trial asked to stop never ends as ready.
    For a real import it never waits: a good-rows import that is at work finishes
    its present group or part and then stops, and an all-or-nothing import that
    is being saved cannot be stopped.
    """
    run = find_run(db, caller, run_id)
    require_run(db, caller, run, kind_of(db, caller, run))
    if run.status in TERMINAL_STATUSES:
        return _progress(run)
    _refuse_if_imported(db, run)
    atomic_apply = not run.dry_run and run.mode == ImportMode.ALL_OR_NOTHING
    held = read_again(
        db,
        select(ImportRun)
        .where(ImportRun.id == run_id, ImportRun.tenant_id == caller.tenant_id)
        .with_for_update(skip_locked=not run.dry_run, key_share=True),
    ).scalar_one_or_none()
    if held is None:
        if atomic_apply:
            raise CancelRefused("an all-or-nothing import cannot be stopped")
        _ask_to_cancel(db, caller, run)
        return _progress(run)
    if held.status in TERMINAL_STATUSES:
        return _progress(held)
    if atomic_apply and held.status == RunStatus.RUNNING:
        raise CancelRefused("an all-or-nothing import cannot be stopped")
    # Again under the lock: it may have been imported while this was asked.
    _refuse_if_imported(db, held)
    _ask_to_cancel(db, caller, held)
    if not _live_claims(db, held, datetime.now(UTC)):
        _end(held, RunStatus.CANCELLED)
        db.flush()
    return _progress(held)


def _ask_to_cancel(db: Session, caller: ImportCaller, run: ImportRun) -> None:
    if _cancel_requested(db, run):
        return
    try:
        with conflict_savepoint(db):
            db.add(
                ImportCancelRequest(
                    tenant_id=run.tenant_id,
                    run_id=run.id,
                    requested_by=str(caller.person_id),
                )
            )
            db.flush()
    except IntegrityError:
        # Someone else asked at the same moment.
        return


def _refuse_if_imported(db: Session, run: ImportRun) -> None:
    if not run.dry_run:
        return
    applied = db.execute(
        select(ImportRun.id).where(
            ImportRun.tenant_id == run.tenant_id, ImportRun.source_run_id == run.id
        )
    ).scalar_one_or_none()
    if applied is not None:
        raise CancelRefused("this trial has been imported and cannot be cancelled")


# ── background jobs ─────────────────────────────────────────────────────────


def assign_work(
    db: Session, caller: ImportCaller, *, run_id: UUID, work_id: UUID
) -> bool:
    """Store which background job works on a run.

    Call it in the transaction that queues the job; all the tasks of one job
    share the id. Returns False, and changes nothing, for a finished run.
    """
    run = _locked_run(db, caller, run_id)
    require_run(db, caller, run, kind_of(db, caller, run))
    if run.status not in _LIVE:
        return False
    run.work_id = work_id
    db.flush()
    return True


def give_up_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    work_id: UUID,
    reason: ImportIssue,
) -> bool:
    """End a run for a background job that has given up on it.

    FOR WORKERS ONLY: it asks no person's right and does not need the kind to
    be installed, so no page or API may call it.

    Acts only while the run is unfinished and `work_id` is still the run's;
    otherwise returns False. Calling it again is harmless. It lets go of the
    file; saved records and counts stay.
    """
    if work_id is None:
        return False
    run = read_again(
        db,
        select(ImportRun)
        .where(ImportRun.id == run_id, ImportRun.tenant_id == tenant_id)
        .with_for_update(key_share=True),
    ).scalar_one_or_none()
    if run is None or run.status not in _LIVE or run.work_id != work_id:
        return False
    if not run.dry_run and run.mode == ImportMode.GOOD_ROWS:
        # The warning always stays. The reason goes with it only when it fits
        # whole: a cut could leave part of something a kind hides.
        warning = "records may have been saved"
        message = f"{reason.message}; {warning}"
        if len(message) > MAX_SAFE_ERROR_MESSAGE:
            message = warning
        reason = ImportIssue(reason.code, message)
    _end(run, RunStatus.FAILED, reason)
    db.flush()
    return True


# -- internals -------------------------------------------------------------

_PARTLY_SAVED = ImportIssue(
    "record_partly_saved",
    "part of a record was saved earlier, so the import cannot safely go on",
)
_MODE_REFUSED = ImportIssue(
    "mode_not_permitted",
    "this import saved as it went, which this kind no longer allows; rows already "
    "saved remain",
)
_IN_PARTS = ImportIssue(
    "parts_not_permitted",
    "this import was made in parts, which this kind does not allow; rows already "
    "saved remain",
)
_NO_OWNER = ImportIssue(
    "run_has_no_owner", "it is not recorded who started this import"
)
_RIGHT_REMOVED = ImportIssue(
    RIGHT_REMOVED_CODE, "the person who started this import may no longer do it"
)
_LIVE = (RunStatus.PENDING, RunStatus.RUNNING)
_BEING_APPLIED = (
    "the same file is already being imported; try again when it has finished"
)
_ROW_ATTRIBUTE = "imports_row"


def _locked_run(db: Session, caller: ImportCaller, run_id: UUID) -> ImportRun:
    # FOR NO KEY UPDATE: a cancel request may still refer to the run.
    run = read_again(
        db,
        select(ImportRun)
        .where(ImportRun.id == run_id, ImportRun.tenant_id == caller.tenant_id)
        .with_for_update(key_share=True),
    ).scalar_one_or_none()
    if run is None:
        raise ImportRunNotFound(f"no import run {run_id} in this tenant")
    return run


def _require_mode(kind: ImportKind, mode: ImportMode) -> None:
    if ImportMode(mode) is ImportMode.GOOD_ROWS and not kind.good_rows_permitted:
        raise ImportRefused(
            "good_rows_not_permitted",
            f"{kind.code} does not permit loading only the good rows",
        )


def _starter_holds(
    db: Session, caller: ImportCaller, run: ImportRun, kind: ImportKind
) -> bool:
    """Whether the person who started the run still has its rights."""
    starter = starter_of(run)
    if starter is None:
        return True  # `_may_continue` ends a run nobody is recorded as starting
    fields = (str(pair[0]) for pair in (run.column_mapping or []))
    try:
        # Looking read-only is not a lost right.
        require_rights(
            db,
            caller,
            kind_rights(kind, fields),
            person_id=starter,
            changing=False,
            audience=run.audience,
        )
    except ImportRefused:
        return False
    return True


def _require_starter(
    db: Session, caller: ImportCaller, run: ImportRun, kind: ImportKind
) -> None:
    if not _starter_holds(db, caller, run, kind):
        raise ImportRefused(_RIGHT_REMOVED.code, _RIGHT_REMOVED.message)


def _authorize(
    db: Session,
    caller: ImportCaller,
    run: ImportRun,
    kind: ImportKind,
    *,
    dry_run: bool,
) -> bool:
    """Whether this call may process the run.

    A caller without rights is refused and changes nothing. When the STARTER's
    right is gone, an unfinished run is ended here and False is returned.
    """
    lapsed = run.status in _LIVE and not _starter_holds(db, caller, run, kind)
    if not lapsed or starter_of(run) != caller.person_id or is_read_only(db, caller):
        require_run(db, caller, run, kind)
    if run.dry_run is not dry_run:
        raise InvalidRunState(
            f"run {run.id} has dry_run={run.dry_run} and cannot be processed by "
            "this entry point"
        )
    if lapsed:
        # A run ends under its lock, on its state as it is now: settlement
        # reaches this without the lock. The first recorded reason stays.
        reload(db, run, with_for_update={"key_share": True})
        if run.status not in _LIVE:
            return True
        _end(run, RunStatus.FAILED, _RIGHT_REMOVED)
        db.flush()
        return False
    return True


def _may_continue(db: Session, run: ImportRun, kind: ImportKind) -> bool:
    """End, with a reason, a run that the rules no longer let go on."""
    issue = None
    if starter_of(run) is None:
        issue = _NO_OWNER
    elif run.mode == ImportMode.GOOD_ROWS:
        parts = _partition_count(db, run)
        if parts and (kind.needs_whole_file or not kind.good_rows_permitted):
            issue = _IN_PARTS
        elif not kind.good_rows_permitted:
            issue = _MODE_REFUSED
    if issue is None:
        return True
    _end(run, RunStatus.FAILED, issue)
    db.flush()
    return False


def _require_source_run(run: ImportRun) -> None:
    if run.source_run_id is None:
        raise InvalidRunState(
            f"apply run {run.id} has no source run — an apply run exists only "
            "as the promotion of a validated dry run"
        )


def _context(db: Session, run: ImportRun) -> KindContext:
    starter = starter_of(run)
    if starter is None:
        raise InvalidRunState(f"run {run.id} has no recorded owner")
    return KindContext(
        db=db,
        tenant_id=run.tenant_id,
        actor_id=starter,
        run_id=run.id,
        destination=run.destination,
        sheet=run.sheet,
        choices=dict(run.choices or {}),
        headings={str(name): str(said) for name, said in run.column_mapping or []},
    )


def set_mapping(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    mapping: ColumnMapping,
    protective_apostrophe: bool | None = None,
) -> None:
    """Match the columns of a check that has not begun. Afterwards it is fixed:
    another matching is another run."""
    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    require_run(db, caller, run, kind)
    if not run.dry_run or run.status != RunStatus.PENDING or run.total_rows:
        raise InvalidRunState("the columns of a check that began stay as they are")
    unknown = set(mapping.fields) - set(kind.fields.names)
    if unknown:
        raise InvalidRunState(f"{run.kind} declares no field {sorted(unknown)}")
    require_rights(db, caller, kind_rights(kind, mapping.fields))
    run.column_mapping = [list(pair) for pair in mapping.pairs]
    run.protective_apostrophe = protective_apostrophe
    run.awaiting_match = False
    db.flush()


def fail_run(
    db: Session, caller: ImportCaller, run_id: UUID, issue: ImportIssue
) -> None:
    """End an unfinished run that no further attempt can carry on. For workers."""
    run = _locked_run(db, caller, run_id)
    if run.status in _LIVE:
        _end(run, RunStatus.FAILED, issue)
        db.flush()


def _pending(
    db: Session, run: ImportRun, records: Sequence[ImportRecord]
) -> tuple[ImportRecord, ...] | None:
    """Records with no saved outcome. The saved row outcomes are the checkpoint.

    Ends the run, and returns None, if a record was saved only in part.
    """
    saved = set(
        db.scalars(
            select(ImportRunRow.row_number).where(
                ImportRunRow.tenant_id == run.tenant_id,
                ImportRunRow.run_id == run.id,
            )
        )
    )
    numbers = {number for record in records for number in record.row_numbers}
    if not saved <= numbers or len(saved) != run.total_rows:
        raise InvalidRunState(
            f"run {run.id} checkpoint does not match its {len(numbers)} source rows"
        )
    pending = []
    for record in records:
        done = saved.intersection(record.row_numbers)
        if not done:
            pending.append(record)
        elif len(done) != len(record.row_numbers):
            _end(run, RunStatus.FAILED, _PARTLY_SAVED)
            db.flush()
            return None
    return tuple(pending)


def _take(
    records: Sequence[ImportRecord], chunk_size: int
) -> tuple[tuple[ImportRecord, ...], tuple[ImportRecord, ...]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    rows = 0
    for index, record in enumerate(records):
        rows += len(record.rows)
        if rows >= chunk_size:
            return tuple(records[: index + 1]), tuple(records[index + 1 :])
    return tuple(records), ()


def _count(run: ImportRun, record: ImportRecord, verdict: Verdict) -> None:
    rows = len(record.rows)
    run.total_rows = (run.total_rows or 0) + rows
    if verdict.status is RowStatus.OK:
        run.ok_rows = (run.ok_rows or 0) + rows
    elif verdict.status is RowStatus.ERROR:
        run.failed_rows = (run.failed_rows or 0) + rows
    else:
        run.skipped_rows = (run.skipped_rows or 0) + rows


def _completion(run: ImportRun) -> RunStatus:
    return RunStatus.COMPLETED_WITH_ERRORS if run.failed_rows else RunStatus.COMPLETED


def _start(run: ImportRun) -> None:
    if run.status == RunStatus.PENDING:
        run.status = RunStatus.RUNNING
        run.started_at = _now()


def _end(run: ImportRun, status: RunStatus, issue: ImportIssue | None = None) -> None:
    run.status = status
    run.completed_at = _now()
    place = None if issue is None else place_of(run, issue.row)
    if issue is not None and place is not None:
        # a joined file: say the sheet and its own row
        issue = replace(
            issue, row=place[1], message=f"{said_place(*place)}: {issue.message}"
        )
    if status is not RunStatus.DRY_RUN_READY:
        run.file_claimed = False
    if issue is not None:
        run.error_code = issue.code
        run.error_message = issue.message
        run.error_field = issue.field
        run.error_row = issue.row


def _row_limit(db: Session, run: ImportRun) -> int:
    """The tenant's row limit for the run's mode."""
    atomic = run.mode == ImportMode.ALL_OR_NOTHING
    spec = row_limit_spec(get_kind(run.kind), atomic)
    # Read afresh: a session or cache may still hold the limit from before.
    return resolve_strict(db, spec, scope=SettingScope.tenant(run.tenant_id))


def row_limit_spec(kind: ImportKind, atomic: bool) -> SettingSpec[int]:
    """The kind's own limit where it declares one, else the general one."""
    if atomic:
        return kind.atomic_max_rows or ATOMIC_MAX_ROWS
    return kind.good_rows_max_rows or GOOD_ROWS_MAX_ROWS


def _over_limit(limit: int, run: ImportRun) -> str:
    atomic = run.mode == ImportMode.ALL_OR_NOTHING
    way = "all or nothing" if atomic else "loading only the good rows"
    return f"the file has more than the limit of {limit} rows for {way}"


def _at_source_row(issue: ImportIssue, records: Sequence[ImportRecord]) -> ImportIssue:
    """The issue with the row a spreadsheet shows, for the run a person reads."""
    if issue.row is None:
        return issue
    for record in records:
        if issue.row in record.row_numbers:
            if not record.source_rows:
                return issue
            found = record.source_rows[record.row_numbers.index(issue.row)]
            return replace(issue, row=found)
    raise ValueError("an issue's row must be one of the records' row_numbers")


def _rows_within_limit(
    db: Session, run: ImportRun, *, data: bytes, kind: ImportKind
) -> tuple[tuple[dict[str, str], ...], tuple[int, ...]] | None:
    """The rows, or None after ending a check that has more than its limit."""
    limit = _row_limit(db, run)
    try:
        return _rows_from_verified_bytes(run, data=data, kind=kind, max_rows=limit)
    except RowCeilingExceeded as exc:
        run.unused_columns = list(unused_columns(exc.columns, _mapping(run)))
        _end(
            run,
            RunStatus.FAILED,
            ImportIssue("row_limit_exceeded", _over_limit(limit, run)),
        )
        db.flush()
        return None


def _mapping(run: ImportRun) -> ColumnMapping:
    pairs = run.column_mapping or []
    return ColumnMapping(tuple((str(pair[0]), str(pair[1])) for pair in pairs))


def _claim_file(db: Session, run: ImportRun) -> None:
    """Promotion claims; a run made before claims existed claims here."""
    if run.file_claimed:
        return
    try:
        with conflict_savepoint(db):
            run.file_claimed = True
            db.flush()
    except IntegrityError:
        raise FileBeingApplied(_BEING_APPLIED) from None


def _cancel_requested(db: Session, run: ImportRun) -> bool:
    return (
        db.scalar(
            select(ImportCancelRequest.id).where(
                ImportCancelRequest.tenant_id == run.tenant_id,
                ImportCancelRequest.run_id == run.id,
            )
        )
        is not None
    )


def _partition_count(db: Session, run: ImportRun) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(ImportPartition)
            .where(
                ImportPartition.tenant_id == run.tenant_id,
                ImportPartition.run_id == run.id,
            )
        )
        or 0
    )


def _live_claims(db: Session, run: ImportRun, moment: datetime) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(ImportPartition)
            .where(
                ImportPartition.tenant_id == run.tenant_id,
                ImportPartition.run_id == run.id,
                ImportPartition.status == "claimed",
                ImportPartition.leased_until >= moment,
            )
        )
        or 0
    )


def _rows_from_verified_bytes(
    run: ImportRun, *, data: bytes, kind: ImportKind, max_rows: int = DEFAULT_MAX_ROWS
) -> tuple[tuple[dict[str, str], ...], tuple[int, ...]]:
    """The rows and their spreadsheet numbers; the run keeps the unused headings."""
    actual_digest = hashlib.sha256(data).hexdigest()
    if actual_digest != run.source_checksum_sha256:
        raise SourceMismatch(
            f"run {run.id} expects bytes digest "
            f"{run.source_checksum_sha256[:12]}…; supplied bytes digest is "
            f"{actual_digest[:12]}…"
        )

    source = SourceDocument(
        file_id=run.source_file_id,
        checksum_sha256=run.source_checksum_sha256,
        layout=SourceLayout(run.source_layout),
        delimiter=run.source_delimiter,
        encoding=run.source_encoding,
    )
    rows, source_rows, unused = _decode_mapped(
        data,
        source=source,
        mapping=_mapping(run),
        fields=kind.fields,
        max_rows=max_rows,
        heading_row=run.heading_row or 1,
    )
    run.unused_columns = list(unused)
    return rows, source_rows


def _progress(run: ImportRun) -> RunProgress:
    return RunProgress(
        run.id,
        run.total_rows,
        run.ok_rows,
        run.failed_rows,
        run.skipped_rows,
        RunStatus(run.status),
    )


def _require_same_source(run: ImportRun, source: SourceDocument) -> None:
    if (
        run.source_file_id != source.file_id
        or run.source_checksum_sha256 != source.checksum_sha256
    ):
        raise SourceMismatch(
            f"run {run.id} validated file {run.source_file_id} with digest "
            f"{run.source_checksum_sha256[:12]}…; promotion offered "
            f"{source.file_id} with {source.checksum_sha256[:12]}…"
        )


def _now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "DEFAULT_ATTEMPTS",
    "DEFAULT_CHUNK_SIZE",
    "Promotion",
    "apply_atomic",
    "apply_next_chunk",
    "assign_work",
    "create_dry_run",
    "get_run",
    "get_run_outcomes",
    "give_up_run",
    "promote",
    "read_choices",
    "records_of",
    "request_cancel",
    "row_limit_spec",
    "run_atomic_apply",
    "set_mapping",
    "start_atomic_apply",
    "validate_next_chunk",
]
