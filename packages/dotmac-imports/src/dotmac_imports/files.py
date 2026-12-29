"""The files of imports: one declared use, one link per file, and their release.

A file may serve several runs (a check, its import, a second check), so the one
link names the file itself. It is released, and the file marked for deletion,
once every run that uses it has ended for the organisation's number of days.
Runs and their rows stay: rows hold a fingerprint, never the file's text.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_files import (
    DeclaredFileStore,
    FileUse,
    StoredFileNotFound,
    attach_file,
    release_file_link,
    request_deletion,
)
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_imports.contracts import RunStatus
from dotmac_imports.models import ImportPartition, ImportRun
from dotmac_imports.settings import KEEP_FILE_DAYS, UNMATCHED_DAYS

FILE_USE_CODE: Final = "imports.source"
_MAX_BYTES: Final = 20 * 1024 * 1024
#: Runs looked at by one clean-up pass of one organisation.
_BATCH: Final = 500

SOURCE_USE: Final = FileUse(
    code=FILE_USE_CODE,
    label="Import files",
    extensions=(".csv", ".xlsx", ".xls"),
    choosable=(".csv", ".xlsx", ".xls"),
    max_bytes=_MAX_BYTES,
    max_bytes_ceiling=_MAX_BYTES,
    tenant_only=True,
)


def keep_file(db: Session, *, tenant_id: UUID, file_id: UUID, now: datetime) -> None:
    """Record that imports uses the file, so nothing else deletes it."""
    attach_file(
        db,
        scope=TenantScope(tenant_id),
        file_id=file_id,
        record_type=FILE_USE_CODE,
        record_id=file_id,
        now=now,
    )


def read_source(db: Session, storage: Any, *, tenant_id: UUID, file_id: UUID) -> bytes:
    """A stored file's bytes, proved to be the file the row describes."""
    store = DeclaredFileStore(storage, FILE_USE_CODE)
    scope = TenantScope(tenant_id)
    target = store.read_target(db, scope=scope, file_ref=file_id)
    return store.read_checked(scope=scope, target=target).content


def _files_of(run: ImportRun) -> set[UUID]:
    return {run.source_file_id} | (
        {run.original_file_id} if run.original_file_id else set()
    )


#: Why a run that never began was ended.
_UNSTARTED: Final = {
    "never_matched": "its columns were never matched",
    "never_started": "it was never checked",
}


def release_run_files(
    db: Session, storage: Any, *, tenant_id: UUID, now: datetime
) -> int:
    """Let go of files whose every run ended long enough ago; returns how many.

    A run that is waiting or working keeps its file however old. A check that
    was never imported has ended when it was checked.
    """
    days = resolve_strict(db, KEEP_FILE_DAYS, scope=SettingScope.tenant(tenant_id))
    cutoff = now - timedelta(days=days)
    unmatched = resolve_strict(db, UNMATCHED_DAYS, scope=SettingScope.tenant(tenant_id))
    stale = now - timedelta(days=unmatched)
    _end_unstarted(db, tenant_id, now=now, before=stale)
    if removal_held(db, tenant_id):  # a legal hold keeps every run's file
        return 0

    old = db.scalars(
        select(ImportRun)
        .where(
            ImportRun.tenant_id == tenant_id,
            ImportRun.files_released_at.is_(None),
            ImportRun.status.not_in((RunStatus.PENDING, RunStatus.RUNNING)),
            or_(
                ImportRun.updated_at < cutoff,
                and_(
                    ImportRun.error_code.in_(_UNSTARTED),
                    ImportRun.updated_at < stale,
                ),
            ),
        )
        .order_by(ImportRun.updated_at, ImportRun.id)
        .limit(_BATCH)
    ).all()
    released = 0
    done: set[UUID] = set()
    for run in old:
        for file_id in _files_of(run) - done:
            done.add(file_id)
            users = db.scalars(
                select(ImportRun).where(
                    ImportRun.tenant_id == tenant_id,
                    or_(
                        ImportRun.source_file_id == file_id,
                        ImportRun.original_file_id == file_id,
                    ),
                )
            ).all()
            if any(
                user.status in (RunStatus.PENDING, RunStatus.RUNNING)
                or _aware(user.updated_at, now)
                >= (stale if user.error_code in _UNSTARTED else cutoff)
                for user in users
            ):
                continue
            scope = TenantScope(tenant_id)
            try:
                link = release_file_link(
                    db,
                    scope=scope,
                    file_id=file_id,
                    record_type=FILE_USE_CODE,
                    record_id=file_id,
                    now=now,
                )
            except StoredFileNotFound:
                link = None
            if link is not None:  # else: not a file imports keeps
                request_deletion(db, scope=scope, file_id=file_id, now=now)
                released += 1
            # Marked either way, so that it never holds up the next batch.
            for user in users:
                user.files_released_at = now
                _keep_age(user)
    db.flush()
    return released


def _end_unstarted(
    db: Session, tenant_id: UUID, *, now: datetime, before: datetime
) -> None:
    """End an upload nobody matched, and a check no worker ever began."""
    never_begun = and_(
        ImportRun.dry_run,
        func.coalesce(ImportRun.total_rows, 0) == 0,
        ~exists().where(
            ImportPartition.tenant_id == ImportRun.tenant_id,
            ImportPartition.run_id == ImportRun.id,
        ),
    )
    for run in db.scalars(
        select(ImportRun)
        .where(
            ImportRun.tenant_id == tenant_id,
            ImportRun.status == RunStatus.PENDING,
            or_(ImportRun.awaiting_match, never_begun),
            ImportRun.updated_at < before,
        )
        .limit(_BATCH)
    ).all():
        code = "never_matched" if run.awaiting_match else "never_started"
        run.status = RunStatus.CANCELLED
        run.completed_at = now
        run.error_code = code
        run.error_message = _UNSTARTED[code]
        _keep_age(run)
    db.flush()


def _keep_age(run: ImportRun) -> None:
    """Housekeeping is no activity: the run stays as old as it was, so that its
    other file is let go too."""
    flag_modified(run, "updated_at")


def _aware(value: datetime, like: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=like.tzinfo)


def run_release_files(session: Session, scope: Scope, run_context: Any) -> JobOutcome:
    from dotmac_imports.host import the_host

    assert isinstance(scope, TenantScope)
    released = release_run_files(
        session,
        the_host().storage,
        tenant_id=scope.tenant_id,
        now=run_context.started_at,
    )
    return JobOutcome(
        detail=f"released {released} import files", counters={"released": released}
    )


RELEASE_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="import_files_release",
        handler="dotmac_imports.files:run_release_files",
        plane="tenant",
        interval_seconds=24 * 3600,
        description="Delete the files of imports that ended long enough ago.",
    ),
)

__all__ = [
    "FILE_USE_CODE",
    "RELEASE_JOBS",
    "SOURCE_USE",
    "keep_file",
    "read_source",
    "release_run_files",
    "run_release_files",
]
