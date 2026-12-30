"""Bounded CSV partitioning and durable parallel-worker claims.

`dotmac-files` continues to own bytes.  This module emits bounded partition
payloads for that owner to store, records only immutable file identities and
checksums, and lets workers claim one partition at a time.  No database
transaction spans creation or retrieval of a stored file.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.orm import Session

from dotmac_imports.access import ImportCaller, require_run
from dotmac_imports.contracts import (
    TERMINAL_STATUSES,
    ColumnMapping,
    ImportMode,
    InvalidRunState,
    MalformedSource,
    RowStatus,
    RunStatus,
    SourceDocument,
    SourceLayout,
    SourceMismatch,
    UnmappedRequiredField,
)
from dotmac_imports.models import ImportPartition, ImportRun, ImportRunRow
from dotmac_imports.reading import find_run, kind_of
from dotmac_imports.records import (
    held_transaction,
    in_write_order,
    key_digest,
    nested,
    record_outcome,
    repeated_records,
    repeated_verdict,
    save_record,
    take_locks,
    trial_refusals,
)
from dotmac_imports.service import (
    _authorize,
    _cancel_requested,
    _claim_file,
    _completion,
    _context,
    _end,
    _live_claims,
    _locked_run,
    _may_continue,
    _over_limit,
    _require_starter,
    _row_limit,
    judge_trial,
    records_of,
)
from dotmac_imports.stored import read_again, reload
from dotmac_imports.tabular import apply_mapping, csv_rows, unused_columns

DEFAULT_PARTITION_ROWS = 200
DEFAULT_PARTITION_BYTES = 8 * 1024 * 1024
DEFAULT_LEASE_SECONDS = 300
#: When to ask again about a part whose lease ran out while it is being saved.
HELD_RETRY_SECONDS = 5
_DIGEST_CHUNK_BYTES = 1024 * 1024
_BOM_TOLERANT = {"utf-8": "utf-8-sig", "utf8": "utf-8-sig"}

_NumberedRow = tuple[int, list[str], dict[str, str]]
_MAX_SOURCE_ROW = 2**31 - 1
SourceOpener = Callable[[], BinaryIO]
PartitionOpener = Callable[[UUID], BinaryIO]


class PartitionError(RuntimeError):
    """A large-import partition cannot be used safely."""


class PartitionPlanInvalid(PartitionError):
    """Partition descriptors are not a complete immutable source plan."""


class PartitionHeld(PartitionError):
    """Nothing can be claimed yet: a part is leased until `until`."""

    def __init__(self, until: datetime) -> None:
        self.until = until
        super().__init__(f"a part is held until {until.isoformat()}")


class PartitionClaimLost(PartitionError):
    """A worker no longer owns the lease it presented."""


_ALREADY_THERE = "record_already_exists"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True, slots=True, repr=False)
class PartitionPayload:
    """One bounded derived CSV object for `dotmac-files` to store."""

    ordinal: int
    start_row: int
    row_count: int
    checksum_sha256: str
    data: bytes
    #: The row a spreadsheet shows for each of the part's rows.
    source_rows: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class PartitionDescriptor:
    """The immutable identity retained after a payload is stored."""

    ordinal: int
    start_row: int
    row_count: int
    file_id: UUID
    checksum_sha256: str
    byte_size: int
    #: `PartitionPayload.source_rows`; without them the rows show no number.
    source_rows: tuple[int, ...] | None = None

    def __post_init__(self) -> None:
        if self.ordinal < 0 or self.start_row < 0 or self.row_count <= 0:
            raise PartitionPlanInvalid("partition ranges must be positive and ordered")
        if self.byte_size <= 0:
            raise PartitionPlanInvalid("partition byte_size must be positive")
        if len(self.checksum_sha256) != 64 or any(
            character not in "0123456789abcdef" for character in self.checksum_sha256
        ):
            raise PartitionPlanInvalid("partition checksum must be lowercase SHA-256")
        numbers = self.source_rows
        if numbers is not None and (
            len(numbers) != self.row_count
            or any(
                type(number) is not int or not 2 <= number <= _MAX_SOURCE_ROW
                for number in numbers
            )
            or any(a >= b for a, b in pairwise(numbers))
        ):
            raise PartitionPlanInvalid(
                "partition source rows must be one rising number from 2 for each row"
            )


@dataclass(frozen=True, slots=True, repr=False)
class PartitionClaim:
    """A detached, opaque lease safe to carry outside a transaction."""

    partition_id: UUID
    run_id: UUID
    tenant_id: UUID
    lease_token: UUID
    file_id: UUID
    ordinal: int
    start_row: int
    row_count: int
    checksum_sha256: str
    byte_size: int
    source_file_id: UUID
    source_checksum_sha256: str
    source_layout: SourceLayout
    source_delimiter: str
    source_encoding: str


@dataclass(frozen=True, slots=True, repr=False)
class PreparedPartition:
    """Verified, bounded rows detached from both storage and a DB session.

    It comes only from `read_claimed_partition`; settlement does not defend
    against rows put together by hand.
    """

    claim: PartitionClaim
    rows: tuple[tuple[tuple[str, str], ...], ...]
    columns: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PartitionProgress:
    run_id: UUID
    partition_id: UUID
    processed: int
    ok: int
    failed: int
    skipped: int
    run_complete: bool


def _verify_source(source: SourceDocument, open_source: SourceOpener) -> None:
    digest = hashlib.sha256()
    try:
        with open_source() as stream:
            while chunk := stream.read(_DIGEST_CHUNK_BYTES):
                digest.update(chunk)
    except (OSError, ValueError):
        raise SourceMismatch(
            "stored source could not be read for verification"
        ) from None
    if digest.hexdigest() != source.checksum_sha256:
        raise SourceMismatch("stored source does not match its recorded SHA-256")


def _raw_rows(
    stream: BinaryIO, source: SourceDocument
) -> tuple[tuple[str, ...], Iterator[_NumberedRow]]:
    if source.layout is not SourceLayout.CSV:
        raise MalformedSource("large-import partitioning currently requires CSV")
    encoding = _BOM_TOLERANT.get(source.encoding.lower(), source.encoding)
    try:
        text = io.TextIOWrapper(stream, encoding=encoding, errors="strict", newline="")
    except LookupError:
        raise MalformedSource("source encoding is unknown") from None
    columns, rows = csv_rows(text, source.delimiter)
    return columns, ((number, cells, values) for _, number, cells, values in rows)


def iter_csv_partitions(
    source: SourceDocument,
    *,
    open_source: SourceOpener,
    partition_rows: int = DEFAULT_PARTITION_ROWS,
    max_partition_bytes: int = DEFAULT_PARTITION_BYTES,
    record_columns: Sequence[str] = (),
) -> Iterator[PartitionPayload]:
    """Verify once, then stream bounded CSV artifacts without loading the file.

    `record_columns` are the source headings of a kind's record key. The rows of
    one record stay in one partition, so they must be next to each other in a
    large file; a key that comes back later is refused.
    """
    if partition_rows <= 0 or max_partition_bytes <= 0:
        raise PartitionPlanInvalid("partition bounds must be positive")
    _verify_source(source, open_source)

    with open_source() as stream:
        columns, numbered = _raw_rows(stream, source)
        ordinal = 0
        start_row = 0
        pending: list[_NumberedRow] = []

        def encode(values: Sequence[_NumberedRow]) -> bytes:
            target = io.StringIO(newline="")
            writer = csv.writer(target, delimiter=source.delimiter, lineterminator="\n")
            writer.writerow(columns)
            # Every cell, those under an empty heading too: a row that only says
            # something there must still say it when the part is read.
            writer.writerows(
                [*cells, *[""] * (len(columns) - len(cells))] for _, cells, _ in values
            )
            try:
                payload = target.getvalue().encode(source.encoding)
            except (LookupError, UnicodeEncodeError):
                raise MalformedSource("partition cannot use source encoding") from None
            return payload

        def part(values: Sequence[_NumberedRow], payload: bytes) -> PartitionPayload:
            return PartitionPayload(
                ordinal=ordinal,
                start_row=start_row,
                row_count=len(values),
                checksum_sha256=hashlib.sha256(payload).hexdigest(),
                data=payload,
                source_rows=tuple(number for number, _, _ in values),
            )

        if set(record_columns) - set(columns):
            raise PartitionPlanInvalid("a record key column is not in the source")

        for record in _adjacent_records(numbered, record_columns):
            if len(encode(record)) > max_partition_bytes:
                raise PartitionPlanInvalid("one record exceeds max_partition_bytes")
            candidate = [*pending, *record]
            if pending and (
                len(candidate) > partition_rows
                or len(encode(candidate)) > max_partition_bytes
            ):
                yield part(pending, encode(pending))
                ordinal += 1
                start_row += len(pending)
                pending = record
            else:
                pending = candidate
        if pending:
            yield part(pending, encode(pending))


def _adjacent_records(
    rows: Iterator[_NumberedRow], record_columns: Sequence[str]
) -> Iterator[list[_NumberedRow]]:
    """Neighbouring rows of one key; a single row when there is no key."""
    if not record_columns:
        for row in rows:
            yield [row]
        return
    closed: set[tuple[str, ...]] = set()
    current: list[_NumberedRow] = []
    key: tuple[str, ...] | None = None
    for numbered in rows:
        found = tuple(numbered[2][column] for column in record_columns)
        if current and found == key and all(found):
            current.append(numbered)
            continue
        if current:
            yield current
            if key is not None and all(key):
                closed.add(key)
        if found in closed:
            raise PartitionPlanInvalid(
                "the rows of one record must be next to each other in a large file"
            )
        current, key = [numbered], found
    if current:
        yield current


def _validate_descriptors(
    descriptors: Sequence[PartitionDescriptor],
) -> tuple[PartitionDescriptor, ...]:
    ordered = tuple(sorted(descriptors, key=lambda item: item.ordinal))
    if not ordered:
        raise PartitionPlanInvalid("a partition plan must contain at least one row")
    expected_start = 0
    seen_files: set[UUID] = set()
    last_source_row = 0
    for ordinal, item in enumerate(ordered):
        if item.ordinal != ordinal or item.start_row != expected_start:
            raise PartitionPlanInvalid(
                "partition ordinals and row ranges must be contiguous"
            )
        if item.file_id in seen_files:
            raise PartitionPlanInvalid("one immutable file cannot back two partitions")
        seen_files.add(item.file_id)
        if item.source_rows:
            if item.source_rows[0] <= last_source_row:
                raise PartitionPlanInvalid(
                    "partition source rows must rise from one part to the next"
                )
            last_source_row = item.source_rows[-1]
        expected_start += item.row_count
    return ordered


def _stored_rows(item: PartitionDescriptor) -> list[int] | None:
    return None if item.source_rows is None else list(item.source_rows)


def register_partition_plan(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    source: SourceDocument,
    descriptors: Sequence[PartitionDescriptor],
) -> tuple[ImportPartition, ...]:
    """Persist one complete immutable plan; identical redelivery is a no-op.

    A plan over the row limit is refused as `MalformedSource`. Make the run and
    register its parts in one transaction, so that rolling back leaves neither.
    """
    ordered = _validate_descriptors(descriptors)
    tenant_id = caller.tenant_id
    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    require_run(db, caller, run, kind)
    _require_starter(db, caller, run, kind)
    if not run.dry_run or run.status != RunStatus.PENDING:
        raise InvalidRunState("partitions can only be registered on a pending dry run")
    if run.mode != ImportMode.GOOD_ROWS or not kind.good_rows_permitted:
        raise InvalidRunState("only a good-rows import is made in parts")
    if kind.needs_whole_file:
        raise InvalidRunState(
            f"{kind.code} looks at the whole file, so it is not made in parts"
        )
    if (
        run.source_file_id != source.file_id
        or run.source_checksum_sha256 != source.checksum_sha256
    ):
        raise SourceMismatch("partition plan belongs to another source")
    if run.heading_row != 1:
        raise InvalidRunState("a file with rows above its headings is not split")
    existing = tuple(
        db.scalars(
            select(ImportPartition)
            .where(
                ImportPartition.tenant_id == tenant_id,
                ImportPartition.run_id == run_id,
            )
            .order_by(ImportPartition.ordinal)
        )
    )
    if existing:
        identity = tuple(
            (
                item.ordinal,
                item.start_row,
                item.row_count,
                item.partition_file_id,
                item.partition_checksum_sha256,
                item.byte_size,
                item.source_rows,
            )
            for item in existing
        )
        offered = tuple(
            (
                item.ordinal,
                item.start_row,
                item.row_count,
                item.file_id,
                item.checksum_sha256,
                item.byte_size,
                _stored_rows(item),
            )
            for item in ordered
        )
        if identity != offered:
            raise PartitionPlanInvalid("a run's partition plan is immutable")
        return existing
    limit = _row_limit(db, run)
    if sum(item.row_count for item in ordered) > limit:
        raise MalformedSource(_over_limit(limit, run))
    for item in ordered:
        db.add(
            ImportPartition(
                tenant_id=tenant_id,
                run_id=run_id,
                ordinal=item.ordinal,
                start_row=item.start_row,
                row_count=item.row_count,
                partition_file_id=item.file_id,
                partition_checksum_sha256=item.checksum_sha256,
                byte_size=item.byte_size,
                source_rows=_stored_rows(item),
                status="pending",
                processed_rows=0,
                attempt_count=0,
            )
        )
    db.flush()
    return tuple(
        db.scalars(
            select(ImportPartition)
            .where(
                ImportPartition.tenant_id == tenant_id,
                ImportPartition.run_id == run_id,
            )
            .order_by(ImportPartition.ordinal)
        )
    )


def claim_partition(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
) -> PartitionClaim | None:
    """Lease the first pending or expired partition.

    Returns None when there is nothing left to do. Raises `PartitionHeld` when
    what is left is leased to another worker, with the time until which it is.
    The run is locked first, so no part starts after a stored cancel request.
    """
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    moment = now or datetime.now(UTC)
    tenant_id = caller.tenant_id
    run = _locked_run(db, caller, run_id)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=run.dry_run):
        return None
    if run.status in TERMINAL_STATUSES or run.status == RunStatus.DRY_RUN_READY:
        return None
    if not _may_continue(db, run, kind) or _finalize(db, run, moment):
        return None
    if _cancel_requested(db, run):
        _held(db, run, moment)
        return None
    token = uuid4()
    candidate = (
        select(ImportPartition.id)
        .where(
            ImportPartition.tenant_id == tenant_id,
            ImportPartition.run_id == run_id,
            ImportPartition.status != "completed",
            or_(
                ImportPartition.status == "pending",
                ImportPartition.leased_until < moment,
            ),
        )
        .order_by(ImportPartition.ordinal)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    claimed_id = db.execute(
        update(ImportPartition)
        .where(ImportPartition.id == candidate)
        .values(
            status="claimed",
            lease_token=token,
            leased_until=moment + timedelta(seconds=lease_seconds),
            attempt_count=ImportPartition.attempt_count + 1,
        )
        .returning(ImportPartition.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if claimed_id is None:
        _held(db, run, moment)
        return None
    partition = db.get(ImportPartition, claimed_id)
    if partition is None:  # pragma: no cover - returned id is the row
        raise PartitionPlanInvalid("claimed partition disappeared")
    reload(db, partition)
    return PartitionClaim(
        partition_id=partition.id,
        run_id=partition.run_id,
        tenant_id=partition.tenant_id,
        lease_token=token,
        file_id=partition.partition_file_id,
        ordinal=partition.ordinal,
        start_row=partition.start_row,
        row_count=partition.row_count,
        checksum_sha256=partition.partition_checksum_sha256,
        byte_size=partition.byte_size,
        source_file_id=run.source_file_id,
        source_checksum_sha256=run.source_checksum_sha256,
        source_layout=SourceLayout(run.source_layout),
        source_delimiter=run.source_delimiter,
        source_encoding=run.source_encoding,
    )


def _held(db: Session, run: ImportRun, moment: datetime) -> None:
    """Say so while any part is unfinished: it is leased, or a worker is still
    saving it past its lease."""
    unfinished, first = db.execute(
        select(
            func.count(ImportPartition.id), func.min(ImportPartition.leased_until)
        ).where(
            ImportPartition.tenant_id == run.tenant_id,
            ImportPartition.run_id == run.id,
            ImportPartition.status != "completed",
        )
    ).one()
    if not unfinished:
        return
    until = moment + timedelta(seconds=HELD_RETRY_SECONDS)
    if first is not None and _utc(first) >= moment:
        until = _utc(first)
    raise PartitionHeld(until)


def finalize_partitioned_run(
    db: Session,
    caller: ImportCaller,
    *,
    run_id: UUID,
    now: datetime | None = None,
) -> bool:
    """Repair/finalize a run after every worker checkpoint has committed.

    Returns True when the run has ended: finished, or cancelled with no part
    still at work.
    """
    run = _locked_run(db, caller, run_id)
    require_run(db, caller, run, kind_of(db, caller, run))
    return _finalize(db, run, now or datetime.now(UTC))


def _finalize(db: Session, run: ImportRun, moment: datetime) -> bool:
    """Decide the run's state. The caller holds the run's lock."""
    if run.status in TERMINAL_STATUSES or run.status == RunStatus.DRY_RUN_READY:
        return True
    aggregates = db.execute(
        select(
            func.count(ImportPartition.id),
            func.sum(ImportPartition.row_count),
            func.sum(case((ImportPartition.status != "completed", 1), else_=0)),
        ).where(
            ImportPartition.tenant_id == run.tenant_id,
            ImportPartition.run_id == run.id,
        )
    ).one()
    partition_count = int(aggregates[0] or 0)
    planned_rows = int(aggregates[1] or 0)
    incomplete = int(aggregates[2] or 0)
    if not partition_count:
        return False
    if incomplete:
        if _cancel_requested(db, run) and not _live_claims(db, run, moment):
            _end(run, RunStatus.CANCELLED)
            db.flush()
            return True
        return False
    if run.total_rows != planned_rows:
        raise InvalidRunState(
            "partition checkpoints do not equal the immutable planned row count"
        )
    if run.dry_run and _cancel_requested(db, run):
        _end(run, RunStatus.CANCELLED)
    elif run.dry_run:
        _refuse_repeats(db, run)
        _end(run, RunStatus.DRY_RUN_READY)
    else:
        _end(run, _completion(run))
    run.completed_at = moment
    db.flush()
    return True


def _refuse_repeats(db: Session, run: ImportRun) -> None:
    """A record that two parts of a trial both hold: as in one file, every one
    but the lowest is refused. The real import takes these refusals over."""
    scope = (ImportRunRow.tenant_id == run.tenant_id, ImportRunRow.run_id == run.id)
    repeated = (
        select(ImportRunRow.identity_sha256)
        .where(*scope, ImportRunRow.identity_sha256.is_not(None))
        .group_by(ImportRunRow.identity_sha256)
        .having(func.count() > 1)
    )
    rows = read_again(
        db,
        select(ImportRunRow)
        .where(*scope, ImportRunRow.identity_sha256.in_(repeated))
        .order_by(ImportRunRow.identity_sha256, ImportRunRow.row_number),
    ).scalars()
    refusal = repeated_verdict().issues[0]
    first: dict[str | None, tuple[int, str | None]] = {}
    for row in rows:
        number, key = first.setdefault(
            row.identity_sha256, (row.row_number, row.record_key_sha256)
        )
        same_record = row.row_number == number or (
            key is not None and row.record_key_sha256 == key
        )
        # Only rows that passed their checks: a refusal of their own stands.
        passed = row.status == RowStatus.OK or row.error_code == _ALREADY_THERE
        if same_record or not passed:
            continue
        if row.status == RowStatus.OK:
            run.ok_rows -= 1
        else:
            run.skipped_rows -= 1
        run.failed_rows += 1
        row.status = RowStatus.ERROR
        row.error_code, row.error_message = refusal.code, refusal.message
        row.error_field = None
    db.flush()


def read_claimed_partition(
    claim: PartitionClaim,
    *,
    open_partition: PartitionOpener,
) -> PreparedPartition:
    """Read, verify and decode one bounded object without a DB session.

    The returned rows are safe to carry into a later settlement transaction.
    Its repr is disabled because imported values are transient material.
    """
    digest = hashlib.sha256()
    read_bytes = 0

    try:
        with open_partition(claim.file_id) as raw:
            while chunk := raw.read(_DIGEST_CHUNK_BYTES):
                read_bytes += len(chunk)
                if read_bytes > claim.byte_size:
                    raise SourceMismatch("partition exceeds its immutable byte_size")
                digest.update(chunk)
        if read_bytes != claim.byte_size or digest.hexdigest() != claim.checksum_sha256:
            raise SourceMismatch(
                "stored partition differs from its immutable descriptor"
            )
        with open_partition(claim.file_id) as raw:
            source = SourceDocument(
                file_id=claim.file_id,
                checksum_sha256=claim.checksum_sha256,
                layout=claim.source_layout,
                delimiter=claim.source_delimiter,
                encoding=claim.source_encoding,
            )
            columns, numbered = _raw_rows(raw, source)
            decoded = tuple(tuple(sorted(values.items())) for _, _, values in numbered)
    except (OSError, ValueError):
        raise SourceMismatch("stored partition could not be read") from None
    if len(decoded) != claim.row_count:
        raise SourceMismatch("stored partition row count differs from its descriptor")
    return PreparedPartition(
        claim=claim,
        rows=decoded,
        columns=tuple(filter(None, columns)),
    )


def validate_claimed_partition(
    db: Session,
    caller: ImportCaller,
    prepared: PreparedPartition,
    *,
    now: datetime | None = None,
) -> PartitionProgress:
    """Judge one claimed partition with no domain writer in scope."""
    return _process_claimed_partition(db, caller, prepared, dry_run=True, now=now)


def apply_claimed_partition(
    db: Session,
    caller: ImportCaller,
    prepared: PreparedPartition,
    *,
    now: datetime | None = None,
) -> PartitionProgress:
    """Save one claimed partition with its row outcomes in one transaction."""
    return _process_claimed_partition(db, caller, prepared, dry_run=False, now=now)


def _process_claimed_partition(
    db: Session,
    caller: ImportCaller,
    prepared: PreparedPartition,
    *,
    dry_run: bool,
    now: datetime | None = None,
) -> PartitionProgress:
    """Verify and settle one bounded partition in the caller's transaction."""
    claim = prepared.claim
    moment = now or datetime.now(UTC)
    if claim.tenant_id != caller.tenant_id:
        raise InvalidRunState("partition run does not exist")
    partition = read_again(
        db,
        select(ImportPartition)
        .where(
            ImportPartition.id == claim.partition_id,
            ImportPartition.tenant_id == claim.tenant_id,
            ImportPartition.run_id == claim.run_id,
        )
        .with_for_update(),
    ).scalar_one_or_none()
    if (
        partition is None
        or partition.status != "claimed"
        or partition.lease_token != claim.lease_token
        or partition.leased_until is None
        or _utc(partition.leased_until) < _utc(moment)
    ):
        raise PartitionClaimLost("partition lease is absent, expired or replaced")
    # The stored part is the authority on what this claim covers.
    if (
        partition.partition_file_id != claim.file_id
        or partition.partition_checksum_sha256 != claim.checksum_sha256
        or partition.start_row != claim.start_row
        or partition.row_count != claim.row_count
        or len(prepared.rows) != partition.row_count
    ):
        raise SourceMismatch("prepared rows do not match the stored partition")
    run = find_run(db, caller, claim.run_id)
    reload(db, run)
    kind = kind_of(db, caller, run)
    if not _authorize(db, caller, run, kind, dry_run=dry_run):
        return PartitionProgress(run.id, partition.id, 0, 0, 0, 0, False)
    if run.status in TERMINAL_STATUSES:
        raise PartitionClaimLost(f"run {run.id} is {run.status}")
    if run.mode != ImportMode.GOOD_ROWS or not kind.good_rows_permitted:
        raise InvalidRunState(f"{kind.code} does not permit this import in parts")
    if (
        run.source_file_id != claim.source_file_id
        or run.source_checksum_sha256 != claim.source_checksum_sha256
        or SourceLayout(run.source_layout) != claim.source_layout
        or run.source_delimiter != claim.source_delimiter
        or run.source_encoding != claim.source_encoding
    ):
        raise SourceMismatch("partition claim no longer matches its source identity")
    mapping = ColumnMapping(
        tuple((str(pair[0]), str(pair[1])) for pair in (run.column_mapping or []))
    )
    missing = kind.fields.required_names - mapping.fields
    if missing:
        raise UnmappedRequiredField(
            f"required field(s) {sorted(missing)} have no source column"
        )
    rows = tuple(apply_mapping(dict(row), mapping) for row in prepared.rows)
    checking = kind.checking()
    context = _context(db, run)
    records = records_of(
        db,
        caller,
        run,
        checking,
        rows,
        tuple(partition.source_rows or ()),
        first_number=claim.start_row + 1,
    )
    counts = {status: 0 for status in RowStatus}
    if not dry_run:
        _claim_file(db, run)
    with nested(db):
        if dry_run:
            _, judged = judge_trial(
                checking, context, records, records, whole_file=False
            )
            for record, verdict, identity in judged:
                record_outcome(db, run, checking, record, verdict, identity=identity)
                counts[verdict.status] += len(record.rows)
        else:
            refusals = trial_refusals(db, run, records)
            with held_transaction(db) as still_held:
                repeated = repeated_records(checking, records)
                # A record the trial refused is not written: nothing to lock.
                wanted = [r for r in records if r.row_numbers[0] not in refusals]
                take_locks(kind, context, wanted)
                for record in in_write_order(checking, records):
                    verdict, result, identity = save_record(
                        kind,
                        context,
                        record,
                        repeated,
                        still_held,
                        refusals.get(record.row_numbers[0]),
                    )
                    record_outcome(db, run, checking, record, verdict, result, identity)
                    counts[verdict.status] += len(record.rows)
        settled = db.execute(
            update(ImportPartition)
            .where(
                ImportPartition.id == claim.partition_id,
                ImportPartition.lease_token == claim.lease_token,
                ImportPartition.status == "claimed",
            )
            .values(
                status="completed",
                processed_rows=claim.row_count,
                lease_token=None,
                leased_until=None,
                completed_at=moment,
            )
            .execution_options(synchronize_session=False)
        )
        if getattr(settled, "rowcount", 0) != 1:
            raise PartitionClaimLost("partition lease was lost before settlement")
        # This update also takes the run's lock, so what is read below includes
        # every part settled before this one, and a cancelled run is refused.
        counted = db.execute(
            update(ImportRun)
            .where(
                ImportRun.id == claim.run_id,
                ImportRun.tenant_id == claim.tenant_id,
                ImportRun.status.in_((RunStatus.PENDING, RunStatus.RUNNING)),
            )
            .values(
                status=RunStatus.RUNNING,
                started_at=func.coalesce(ImportRun.started_at, moment),
                total_rows=ImportRun.total_rows + claim.row_count,
                ok_rows=ImportRun.ok_rows + counts[RowStatus.OK],
                failed_rows=ImportRun.failed_rows + counts[RowStatus.ERROR],
                skipped_rows=ImportRun.skipped_rows + counts[RowStatus.SKIPPED],
            )
            .execution_options(synchronize_session=False)
        )
        if getattr(counted, "rowcount", 0) != 1:
            raise PartitionClaimLost(f"run {claim.run_id} has ended")
        # Under the run's lock: parts need not all have the same headings.
        reload(db, run)
        unused = unused_columns(prepared.columns, mapping)
        run.unused_columns = list(dict.fromkeys([*(run.unused_columns or ()), *unused]))
        db.flush()
        digests = [key_digest(checking.record_key, record) for record in records]
        _require_unsplit(db, claim, [item for item in digests if item is not None])

    reload(db, run)
    complete = _finalize(db, run, moment) and run.status != RunStatus.CANCELLED
    return PartitionProgress(
        run.id,
        partition.id,
        claim.row_count,
        counts[RowStatus.OK],
        counts[RowStatus.ERROR],
        counts[RowStatus.SKIPPED],
        complete,
    )


def _require_unsplit(db: Session, claim: PartitionClaim, digests: list[str]) -> None:
    if not digests:
        return
    elsewhere = db.scalar(
        select(ImportRunRow.id)
        .where(
            ImportRunRow.tenant_id == claim.tenant_id,
            ImportRunRow.run_id == claim.run_id,
            ImportRunRow.record_key_sha256.in_(digests),
            or_(
                ImportRunRow.row_number <= claim.start_row,
                ImportRunRow.row_number > claim.start_row + claim.row_count,
            ),
        )
        .limit(1)
    )
    if elsewhere is not None:
        raise PartitionPlanInvalid("a record's rows are split over two partitions")


def clone_partition_plan(
    db: Session, *, source_run: ImportRun, target_run: ImportRun
) -> None:
    """Give a promoted apply run the exact immutable partition plan."""
    partitions = tuple(
        db.scalars(
            select(ImportPartition)
            .where(
                ImportPartition.tenant_id == source_run.tenant_id,
                ImportPartition.run_id == source_run.id,
            )
            .order_by(ImportPartition.ordinal)
        )
    )
    for partition in partitions:
        db.add(
            ImportPartition(
                tenant_id=target_run.tenant_id,
                run_id=target_run.id,
                ordinal=partition.ordinal,
                start_row=partition.start_row,
                row_count=partition.row_count,
                partition_file_id=partition.partition_file_id,
                partition_checksum_sha256=partition.partition_checksum_sha256,
                byte_size=partition.byte_size,
                source_rows=partition.source_rows,
                status="pending",
                processed_rows=0,
                attempt_count=0,
            )
        )
    db.flush()


def require_unpartitioned(db: Session, run: ImportRun) -> None:
    count = db.scalar(
        select(func.count())
        .select_from(ImportPartition)
        .where(
            ImportPartition.tenant_id == run.tenant_id,
            ImportPartition.run_id == run.id,
        )
    )
    if count:
        raise InvalidRunState(
            "partitioned runs must use the claimed-partition entry points"
        )


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_PARTITION_BYTES",
    "DEFAULT_PARTITION_ROWS",
    "PartitionClaim",
    "PartitionClaimLost",
    "PartitionDescriptor",
    "PartitionError",
    "PartitionHeld",
    "PartitionPayload",
    "PartitionPlanInvalid",
    "PartitionProgress",
    "PreparedPartition",
    "apply_claimed_partition",
    "claim_partition",
    "clone_partition_plan",
    "finalize_partitioned_run",
    "iter_csv_partitions",
    "read_claimed_partition",
    "register_partition_plan",
    "require_unpartitioned",
    "validate_claimed_partition",
]
