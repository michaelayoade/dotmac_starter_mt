"""Rows become records, records are judged and saved, outcomes are written.

Internal to the module: the entry points that check who is asking are in
`service` and `partitioning`. Nothing here commits or rolls back.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final

from dotmac_kernel.file_origin import loading_a_file
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session, SessionTransaction

from dotmac_imports.contracts import (
    MAX_SAFE_ERROR_MESSAGE,
    ImportIssue,
    ImportMode,
    RowRejected,
    RowSkipped,
    RowStatus,
    RunStatus,
    WriterCommitted,
)
from dotmac_imports.kinds import (
    CheckingKind,
    ImportKind,
    ImportRecord,
    KindContext,
)
from dotmac_imports.models import ImportRun, ImportRunRow

_REPEATED = ImportIssue(
    "record_repeated_in_file", "this file has the same record more than once"
)
_UNCERTAIN = ImportIssue(
    "record_identity_uncertain",
    "it cannot be told for certain whether this record is already there",
)
_THERE = ImportIssue("record_already_exists", "this record is already there")

#: Advisory lock buckets in one set. A transaction takes at most two sets, 512
#: locks, however large its file: PostgreSQL's lock table is shared by everyone,
#: and one lock per record exhausts it with three large files.
LOCK_BUCKETS: Final = 256


@dataclass(frozen=True, slots=True)
class Verdict:
    """What one record is: to be written (OK), refused or left alone."""

    status: RowStatus
    issues: tuple[ImportIssue, ...] = ()


def _key_of(record_key: Sequence[str], row: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(row.get(name, "") for name in record_key)


def key_digest(record_key: Sequence[str], record: ImportRecord) -> str | None:
    if not record_key:
        return None
    key = _key_of(record_key, record.first)
    if not all(key):
        return None
    encoded = json.dumps(key, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


#: A row in the form a kind reads, and what was wrong with its cells.
ReadRow = Callable[
    [Mapping[str, str], int], tuple[Mapping[str, str], tuple[ImportIssue, ...]]
]


def group(
    record_key: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    *,
    first_number: int = 1,
    source_rows: Sequence[int] = (),
    read: ReadRow | None = None,
    one_record: bool = False,
) -> tuple[ImportRecord, ...]:
    """Records in the order their first row appears. A row with a blank key
    part stays on its own and is refused by `judge`."""
    wrong: list[tuple[ImportIssue, ...]] = [()] * len(rows)
    if read is not None:
        read_rows = [read(row, first_number + index) for index, row in enumerate(rows)]
        rows = [row for row, _ in read_rows]
        wrong = [issues for _, issues in read_rows]
    if one_record and rows:
        return (
            ImportRecord(
                tuple(rows),
                tuple(range(first_number, first_number + len(rows))),
                tuple(source_rows),
                tuple(issue for issues in wrong for issue in issues),
            ),
        )
    if not record_key:
        return tuple(
            ImportRecord(
                (row,),
                (first_number + index,),
                (source_rows[index],) if source_rows else (),
                wrong[index],
            )
            for index, row in enumerate(rows)
        )
    grouped: dict[object, list[int]] = {}
    for index, row in enumerate(rows):
        key = _key_of(record_key, row)
        grouped.setdefault(key if all(key) else index, []).append(index)
    return tuple(
        ImportRecord(
            tuple(rows[index] for index in members),
            tuple(first_number + index for index in members),
            tuple(source_rows[index] for index in members) if source_rows else (),
            tuple(issue for index in members for issue in wrong[index]),
        )
        for members in grouped.values()
    )


def in_write_order(
    kind: CheckingKind, records: Sequence[ImportRecord]
) -> tuple[ImportRecord, ...]:
    """Records that bring their own number go before those that need one."""
    own = kind.has_own_number
    if own is None:
        return tuple(records)
    return tuple(
        sorted(records, key=lambda record: bool(record.issues) or not own(record))
    )


def readable(records: Iterable[ImportRecord]) -> tuple[ImportRecord, ...]:
    """The records whose every cell could be read: what a kind's code may see."""
    return tuple(record for record in records if not record.issues)


def repeated_records(
    kind: CheckingKind, records: Sequence[ImportRecord]
) -> dict[int, int]:
    """By first row number: 0 where the record's identity came earlier in the
    file, else the earlier row it says the same as (the kind's `twins`)."""
    seen: set[str] = set()
    alike: dict[str, int] = {}
    repeated: dict[int, int] = {}
    for record in readable(records):
        row = record.row_numbers[0]
        identity = kind.identity(record)
        if identity is None:
            continue
        if identity in seen:
            repeated[row] = 0
        seen.add(identity)
        if kind.twins is not None and row not in repeated:
            said = kind.twins.key(record)
            if said is not None and alike.setdefault(said, row) != row:
                repeated[row] = alike[said]
    return repeated


def _key_required(
    kind: CheckingKind, context: KindContext, record: ImportRecord
) -> ImportIssue:
    """Names the blank column by the file's own heading; where the file has no
    such column, by the heading the kind gives it."""
    name = next(n for n in kind.record_key if not record.first.get(n))
    known = {spec.name: spec.heading for spec in kind.fields.fields}
    said = context.headings.get(name) or known.get(name) or name
    return ImportIssue(
        "record_key_required",
        f'"{said[:100]}" is blank: every row needs it',
        field=name,
    )


def judge(
    kind: CheckingKind,
    context: KindContext,
    record: ImportRecord,
    repeated: Mapping[int, int],
) -> Verdict:
    """The trial's whole decision about one record. It holds no writer."""
    if record.issues:
        return Verdict(RowStatus.ERROR, record.issues)
    if kind.record_key and not all(_key_of(kind.record_key, record.first)):
        return Verdict(RowStatus.ERROR, (_key_required(kind, context, record),))
    try:
        issues = tuple(kind.check(context, record))
    except RowSkipped as skipped:
        return Verdict(RowStatus.SKIPPED, (skipped.issue,))
    require_issues(issues)
    if issues:
        return Verdict(RowStatus.ERROR, issues)
    if record.row_numbers[0] in repeated:
        first = repeated[record.row_numbers[0]]
        if not first or kind.twins is None:
            return Verdict(RowStatus.ERROR, (_REPEATED,))
        waits = kind.twins.asks(context, record, first)
        if waits is not None:
            return Verdict(RowStatus.SKIPPED, (waits,))
    if kind.identity(record) is None:
        return Verdict(RowStatus.ERROR, (_UNCERTAIN,))
    if kind.exists(context, record):
        return Verdict(RowStatus.SKIPPED, (_THERE,))
    return Verdict(RowStatus.OK)


def require_issues(issues: Sequence[object]) -> None:
    if any(not isinstance(issue, ImportIssue) for issue in issues):
        raise TypeError(
            "a kind's check must return ImportIssue values; raw strings are not "
            "persistence-safe"
        )


def identity_digest(identity: str | None) -> str | None:
    return None if identity is None else hashlib.sha256(identity.encode()).hexdigest()


def repeated_verdict() -> Verdict:
    return Verdict(RowStatus.ERROR, (_REPEATED,))


def record_outcome(
    db: Session,
    run: ImportRun,
    kind: CheckingKind,
    record: ImportRecord,
    verdict: Verdict,
    result: dict[str, object] | None = None,
    identity: str | None = None,
) -> None:
    code = message = field = None
    if verdict.issues:
        field = verdict.issues[0].field
        code, message = _detail(verdict.issues)
    digest = key_digest(kind.record_key, record)
    if kind.leaves_out and verdict.status is RowStatus.ERROR:
        result = {"left_out": name_of(kind, record)}
    if kind.leaves_out and run.dry_run:
        # the document's own number, to see one that stands in two parts
        result = {**(result or {}), "number": name_of(kind, record)}
    source_rows = record.source_rows or (None,) * len(record.rows)
    places = [place_of(run, number) for number in source_rows]
    for number, source_row, row, place in zip(
        record.row_numbers, source_rows, record.rows, places, strict=True
    ):
        db.add(
            ImportRunRow(
                tenant_id=run.tenant_id,
                run_id=run.id,
                row_number=number,
                source_row=source_row,
                source_part=None if place is None else place[0],
                source_part_row=None if place is None else place[1],
                row_fingerprint_sha256=_fingerprint(row),
                record_key_sha256=digest,
                identity_sha256=identity,
                status=verdict.status,
                error_code=code,
                error_message=message,
                error_field=field,
                result=result,
            )
        )


def name_of(kind: CheckingKind, record: ImportRecord) -> str:
    """A document by what tells it apart: its own numbers. A private value or
    one looked up in another record is not said."""
    fields = {f.name: f for f in kind.fields.fields}
    said = (
        record.first.get(name, "")
        for name in kind.record_key
        if name in fields
        and not fields[name].private
        and fields[name].value_type != "reference"
    )
    return " ".join(one for one in said if one)[:200]


def refused_documents(db: Session, run: ImportRun, kind: ImportKind) -> int:
    """How many whole documents a check refused, where leaving them out is all
    that stands in the way; 0 where that is not offered."""
    if not (
        kind.leaves_out
        and run.dry_run
        and run.status == RunStatus.DRY_RUN_READY
        and run.mode == ImportMode.ALL_OR_NOTHING
        and run.failed_rows
        and run.ok_rows
    ):
        return 0
    keys = db.scalars(
        select(ImportRunRow.record_key_sha256).where(
            ImportRunRow.tenant_id == run.tenant_id,
            ImportRunRow.run_id == run.id,
            ImportRunRow.status == RowStatus.ERROR,
        )
    ).all()
    # a refused row of no document could belong to any: the file is broken
    if any(key is None for key in keys) or split_numbers(db, run):
        return 0
    return len(set(keys))


def _bare(number: str) -> str:
    return " ".join(number.split()).casefold()


def split_numbers(db: Session, run: ImportRun) -> tuple[str, ...]:
    """The numbers of refused documents that another document of the file has
    too, whatever its supplier: without case and outer spaces. Leaving one part
    out would load the other alone, and the corrected row would later be passed
    over as already there. A refused document without a number of its own counts
    as one: nothing says it stands alone."""
    rows = db.execute(
        select(ImportRunRow.record_key_sha256, ImportRunRow.status, ImportRunRow.result)
        .where(ImportRunRow.tenant_id == run.tenant_id, ImportRunRow.run_id == run.id)
        .order_by(ImportRunRow.row_number)
    ).all()
    documents: dict[str, set[str | None]] = {}
    said: dict[str, str] = {}
    refused: list[str] = []
    for key, status, result in rows:
        number = str((result or {}).get("number", ""))
        bare = _bare(number)
        documents.setdefault(bare, set()).add(key)
        said.setdefault(bare, number)
        if status == RowStatus.ERROR:
            refused.append(bare)
    return tuple(
        said[bare]
        for bare in dict.fromkeys(refused)
        if not bare or len(documents[bare]) > 1
    )


def place_of(run: ImportRun, source_row: int | None) -> tuple[str, int] | None:
    """Where a row of a joined file stood; its first row is row 2."""
    places = run.row_places
    if not places or source_row is None or not 2 <= source_row < len(places) + 2:
        return None
    sheet, row = places[source_row - 2]
    return str(sheet), int(str(row))


def said_place(sheet: str, row: int) -> str:
    return f"{sheet} row {row}" if sheet else f"Row {row}"


def _detail(issues: Sequence[ImportIssue]) -> tuple[str, str]:
    if len(issues) == 1:
        return issues[0].code, issues[0].message
    first, *others = (f"{issue.code}: {issue.message}" for issue in issues)
    # Without its label the first reason always fits.
    message = first if len(first) <= MAX_SAFE_ERROR_MESSAGE else issues[0].message
    return "multiple_validation_errors", join_whole(message, others)


def join_whole(first: str, others: Iterable[str]) -> str:
    """`first`, which fits, then each of `others` that still fits, joined whole:
    a cut could leave part of something a kind hides."""
    message = first
    for other in others:
        joined = f"{message}; {other}"
        if len(joined) <= MAX_SAFE_ERROR_MESSAGE:
            message = joined
    return message


def _fingerprint(row: Mapping[str, str]) -> str:
    canonical = json.dumps(
        {str(key): str(value) for key, value in row.items()},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# ── locks ───────────────────────────────────────────────────────────────────


def lock_bucket(space: str, name: str) -> int:
    digest = hashlib.sha256(f"{space}:{name}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % LOCK_BUCKETS


def take_locks(
    kind: ImportKind, context: KindContext, records: Sequence[ImportRecord]
) -> None:
    """Every lock of this transaction, before its first write.

    First a kind's own row locks in name order, or the buckets of its default
    lock names, which all kinds of a tenant share: two kinds may lock the same
    account. Then the buckets of its record identities, which are the kind's
    own. Each set is taken in bucket order. Number series are locked later, by
    the writer.

    A large file takes nearly every bucket, so two large imports of the same
    kind wait for each other. That is accepted.
    """
    db = context.db
    # SQLite has one writer at a time; PostgreSQL is what two workers share.
    shared = db.get_bind().dialect.name == "postgresql"
    if shared:
        # Here and not on top: only a worker that saves needs the kernel's
        # publishing kit, and a web app need not load it to offer an upload.
        from dotmac_kernel.resource_api import require_read_committed

        require_read_committed(db)
    records = readable(records)
    names = sorted(set(kind.locks(context, records)))
    named: set[int] = set()
    if kind.acquire is not None:
        for name in names:
            kind.acquire(context, name)
    else:
        named.update(lock_bucket("lock", name) for name in names)
    identities = {kind.identity(record) for record in records}
    own = {
        lock_bucket(f"record:{kind.code}", item)
        for item in identities
        if item is not None
    }
    if not shared:
        return
    tenant = f"imports:{context.tenant_id}"
    keys = [f"{tenant}:{bucket}" for bucket in sorted(named)]
    keys += [f"{tenant}:{kind.code}:{bucket}" for bucket in sorted(own)]
    for key in keys:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": key},
        )


# ── the guard around a kind's code ──────────────────────────────────────────

_ENDS_TRANSACTION = re.compile(
    r"(commit|end|abort|begin|start\s+transaction|prepare\s+transaction"
    r"|rollback(?!\s+((work|transaction)\s+)?to\b))\b",
    re.IGNORECASE,
)
_NOT_CODE = re.compile(
    # An E'...' string escapes with backslashes, so comes before a plain one.
    r"(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'|"
    r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|(\$\w*\$).*?\1",
    re.DOTALL,
)


def ends_transaction(statement: str) -> bool:
    """Whether any statement in this SQL text begins or ends a transaction.
    Savepoints are allowed: they end nothing."""
    code = _NOT_CODE.sub(" ", statement)
    return any(_ENDS_TRANSACTION.match(part.strip()) for part in code.split(";"))


def _transaction_id(db: Session) -> Any:
    if db.get_bind().dialect.name != "postgresql":
        return None
    return db.execute(text("SELECT txid_current()")).scalar_one()


StillHeld = Callable[[SessionTransaction], None]


@contextmanager
def held_transaction(db: Session) -> Iterator[StillHeld]:
    """Run a kind's code without letting it end the engine's transaction.

    A commit or rollback by the session, the connection or SQL text is refused
    before it reaches the database. The yielded function, given the engine's
    savepoint, also finds a transaction ended any other way. A refusal the kind
    swallows still fails the block.
    """
    connection = db.connection()
    root = db.get_transaction()
    identity = _transaction_id(db)
    broken: list[bool] = []

    def refuse() -> None:
        broken.append(True)
        raise WriterCommitted("a kind's code may not end the transaction")

    def on_session_commit(session: Session) -> None:
        if session.get_nested_transaction() is None:
            refuse()

    def on_end(*_: Any) -> None:
        refuse()

    def on_statement(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        if ends_transaction(statement):
            refuse()

    listeners: tuple[tuple[Any, str, Callable[..., None]], ...] = (
        (db, "before_commit", on_session_commit),
        (connection, "commit", on_end),
        (connection, "rollback", on_end),
        (connection, "before_cursor_execute", on_statement),
    )

    def still_held(savepoint: SessionTransaction) -> None:
        if (
            broken
            or db.get_transaction() is not root
            or db.get_nested_transaction() is not savepoint
            or _transaction_id(db) != identity
        ):
            raise WriterCommitted("a kind's code ended the engine's transaction")

    for target, name, listener in listeners:
        event.listen(target, name, listener)
    try:
        yield still_held
        if broken:
            refuse()
    except WriterCommitted:
        raise
    except Exception as exc:
        if broken:
            raise WriterCommitted("a kind's code may not end the transaction") from exc
        raise
    finally:
        for target, name, listener in listeners:
            event.remove(target, name, listener)


class _Discard(Exception):
    """Leaves a savepoint by rolling it back."""


@contextmanager
def nested(db: Session) -> Iterator[SessionTransaction]:
    """A savepoint kept if the block ends well.

    Every savepoint of the engine is the Kernel's `conflict_savepoint`: a host
    whose command boundary refuses other completions admits this one.
    """
    with conflict_savepoint(db):
        savepoint = db.get_nested_transaction()
        assert savepoint is not None
        yield savepoint


@contextmanager
def discarded(db: Session) -> Iterator[SessionTransaction]:
    """A savepoint that is always rolled back: what a check wrote never stays."""
    with contextlib.suppress(_Discard), nested(db) as savepoint:
        yield savepoint
        raise _Discard


def write_record(
    kind: ImportKind, context: KindContext, record: ImportRecord
) -> tuple[Verdict, dict[str, object] | None]:
    """Call the writer. `RowRejected` is the expected refusal."""
    try:
        # the one place a load writes: nothing starts by itself from a record
        # moved in; daily work that comes by file is as if typed
        with loading_a_file(not kind.daily):
            result = dict(kind.write(context, record))
            context.db.flush()
    except RowRejected as exc:
        return Verdict(RowStatus.ERROR, (exc.issue,)), None
    return Verdict(RowStatus.OK), result


def trial_refusals(
    db: Session, run: ImportRun, records: Sequence[ImportRecord]
) -> dict[int, ImportIssue]:
    """What the trial behind this import refused, by each record's first row."""
    numbers = [number for record in records for number in record.row_numbers]
    if not numbers:
        return {}
    refused = {
        row.row_number: ImportIssue(
            str(row.error_code), str(row.error_message), field=row.error_field
        )
        for row in db.scalars(
            select(ImportRunRow).where(
                ImportRunRow.tenant_id == run.tenant_id,
                ImportRunRow.run_id == run.source_run_id,
                ImportRunRow.status == RowStatus.ERROR,
                ImportRunRow.row_number >= min(numbers),
                ImportRunRow.row_number <= max(numbers),
            )
        )
    }
    return {
        record.row_numbers[0]: refused[number]
        for record in records
        for number in reversed(record.row_numbers)
        if number in refused
    }


def save_record(
    kind: ImportKind,
    context: KindContext,
    record: ImportRecord,
    repeated: Mapping[int, int],
    still_held: StillHeld,
    refusal: ImportIssue | None,
) -> tuple[Verdict, dict[str, object] | None, str | None]:
    """Judge and write one record of a good-rows import inside its own
    savepoint: saved whole, or nothing of it, its check included. A record the
    trial refused keeps that refusal and is neither checked nor written."""
    db = context.db
    outer = db.get_nested_transaction()
    assert outer is not None
    result = None
    verdict = Verdict(RowStatus.ERROR, (refusal,) if refusal else record.issues)
    identity = None
    saved = False
    with contextlib.suppress(_Discard), nested(db) as savepoint:
        if refusal is None:
            verdict = judge(kind.checking(), context, record, repeated)
        if verdict.status is RowStatus.OK:
            verdict, result = write_record(kind, context, record)
        if not record.issues:
            identity = identity_digest(kind.identity(record))
        if verdict.status is not RowStatus.OK:
            # Roll back first: after a refused statement the database answers
            # nothing until then, the check of the transaction included.
            raise _Discard
        still_held(savepoint)
        saved = True
    if not saved:
        still_held(outer)
    return verdict, result, identity


__all__ = [
    "LOCK_BUCKETS",
    "StillHeld",
    "Verdict",
    "discarded",
    "ends_transaction",
    "group",
    "held_transaction",
    "identity_digest",
    "in_write_order",
    "join_whole",
    "judge",
    "key_digest",
    "lock_bucket",
    "nested",
    "readable",
    "record_outcome",
    "repeated_records",
    "repeated_verdict",
    "require_issues",
    "save_record",
    "take_locks",
    "trial_refusals",
    "write_record",
]
