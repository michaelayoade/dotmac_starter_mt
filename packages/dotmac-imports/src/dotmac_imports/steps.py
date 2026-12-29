"""One function carries a run forward by one step.

A runner task calls it (`dotmac_imports.tasks`); until an application has its
runner, its own worker calls the same function with the run's id. It acts as
the person who started the run, whose rights are asked again at every step, and
it opens its own short transactions: a file is never read inside one.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_imports.access import ImportCaller, PeopleResolver, starter_of
from dotmac_imports.contracts import (
    ImportIssue,
    ImportMode,
    ImportRefused,
    ImportRunNotFound,
    MalformedSource,
    RunStatus,
    SourceMismatch,
    UnknownImportKind,
    UnmappedRequiredField,
)
from dotmac_imports.models import ImportPartition, ImportRun
from dotmac_imports.partitioning import (
    apply_claimed_partition,
    claim_partition,
    read_claimed_partition,
    validate_claimed_partition,
)
from dotmac_imports.service import (
    DEFAULT_CHUNK_SIZE,
    Transaction,
    apply_next_chunk,
    fail_run,
    run_atomic_apply,
    validate_next_chunk,
)
from dotmac_imports.undo import UndoRefused, carry_out, drop_undo, undo_waiting

#: The stored bytes of a file of one organisation: (tenant_id, file_id).
OpenFile = Callable[[UUID, UUID], bytes]

_LIVE = (RunStatus.PENDING, RunStatus.RUNNING)


def do_next_step(
    transaction: Transaction,
    people: PeopleResolver,
    *,
    tenant_id: UUID,
    run_id: UUID,
    open_file: OpenFile,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> bool:
    """Do the next piece of work on a run: a group of rows, a part, a whole
    all-or-nothing file, or a take-back that was asked. Returns True while there
    is more to do.

    Safe to call again after any failure. A file that cannot be read as the run
    says ends the run with a reason; any other failure is raised, so the caller
    tries again.
    """
    with transaction() as db:
        found = _state(db, tenant_id, run_id)
        asker = None if found else undo_waiting(db, tenant_id, run_id)
    if asker is not None:
        _take_back(transaction, ImportCaller(tenant_id, asker, people), run_id)
    if found is None:
        return False
    file_id, starter, dry_run, mode, parts = found
    caller = ImportCaller(tenant_id, starter, people)
    try:
        if parts:
            _part(transaction, caller, run_id, tenant_id, dry_run, open_file)
        else:
            data = open_file(tenant_id, file_id)
            if dry_run:
                with transaction() as db:
                    validate_next_chunk(
                        db, caller, run_id=run_id, data=data, chunk_size=chunk_size
                    )
            elif mode == ImportMode.ALL_OR_NOTHING:
                run_atomic_apply(transaction, caller, run_id=run_id, data=data)
            else:
                with transaction() as db:
                    apply_next_chunk(
                        db, caller, run_id=run_id, data=data, chunk_size=chunk_size
                    )
    except (MalformedSource, SourceMismatch, UnmappedRequiredField) as exc:
        # The exception's own words may quote the file; they are not stored.
        with transaction() as db:
            fail_run(db, caller, run_id, _why(exc))
        return False
    with transaction() as db:
        return _state(db, tenant_id, run_id) is not None


def _take_back(transaction: Transaction, caller: ImportCaller, run_id: UUID) -> None:
    """All of it in one save. Where the person may no longer do it, the asking is
    dropped and nothing is changed."""
    try:
        with transaction() as db:
            carry_out(db, caller, run_id=run_id)
    except (ImportRefused, ImportRunNotFound, UnknownImportKind, UndoRefused) as no:
        why = (
            str(no)
            if isinstance(no, UndoRefused)
            else "Whoever asked may no longer do it."
        )
        with transaction() as db:
            drop_undo(db, caller.tenant_id, run_id, why=why)


def _state(
    db: Session, tenant_id: UUID, run_id: UUID
) -> tuple[UUID, UUID, bool, str, int] | None:
    """What the next step needs, or None when nothing is left to do."""
    run = db.scalar(
        select(ImportRun).where(
            ImportRun.tenant_id == tenant_id, ImportRun.id == run_id
        )
    )
    if run is None or run.status not in _LIVE:
        return None
    starter = starter_of(run)
    if starter is None:
        return None
    parts = db.scalar(
        select(func.count())
        .select_from(ImportPartition)
        .where(
            ImportPartition.tenant_id == tenant_id,
            ImportPartition.run_id == run_id,
        )
    )
    return run.source_file_id, starter, run.dry_run, run.mode, int(parts or 0)


def _part(
    transaction: Transaction,
    caller: ImportCaller,
    run_id: UUID,
    tenant_id: UUID,
    dry_run: bool,
    open_file: OpenFile,
) -> None:
    with transaction() as db:
        claim = claim_partition(db, caller, run_id=run_id)
    if claim is None:
        return
    prepared = read_claimed_partition(
        claim,
        open_partition=lambda file_id: io.BytesIO(open_file(tenant_id, file_id)),
    )
    settle = validate_claimed_partition if dry_run else apply_claimed_partition
    with transaction() as db:
        settle(db, caller, prepared)


def _why(exc: Exception) -> ImportIssue:
    if isinstance(exc, SourceMismatch):
        return ImportIssue("file_changed", "the stored file is not the checked one")
    if isinstance(exc, UnmappedRequiredField):
        return ImportIssue(
            "required_column_missing", "a required column has no heading in the file"
        )
    return ImportIssue("file_unreadable", "the file cannot be read as it was set up")


__all__ = ["OpenFile", "do_next_step"]
