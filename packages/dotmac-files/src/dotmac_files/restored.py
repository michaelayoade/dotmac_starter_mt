"""Putting a lost or damaged file back from a restored copy of the storage.

The copy is what a restore of the files backup made, in a new directory or
volume. The deployment names it for one storage code and mounts it read only.
It is no storage: it can only be read, no setting sends uploads there and no
job deletes there. Only the content recorded for an existing row is taken from
it, at that row's own key.
"""

from __future__ import annotations

import hashlib
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import IO, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.cleanup import StorageNotInstalled, installed_provider
from dotmac_files.contracts import (
    ForeignScopeFile,
    Found,
    IntegrityMismatch,
    StoredObjectRef,
)
from dotmac_files.kept import BAD_STATES
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_files.models import TenantRemovedObject, TenantStoredFile
from dotmac_files.physical import _require_own_content, examine_object, scope_prefix
from dotmac_files.providers import ObjectMissing, StorageError
from dotmac_files.service import reconciliation_target, record_check

PUT_BACK_ACTION: Final = "files.file.put_back"
_CHUNK: Final = 65_536

NO_COPY: Final = LocalizedText(
    "files.put_back.no_copy",
    "No restored copy is named. Restore the files backup into a new volume"
    " (dotmac-deployment-foundation backup-restore-files), name it in the"
    " deployment and try again",
)
ELSEWHERE: Final = LocalizedText(
    "files.put_back.elsewhere",
    "This storage is a connected one: put the file back there, then Try again",
)
NOT_IN_COPY: Final = LocalizedText(
    "files.put_back.not_in_copy", "The restored copy doesn't hold this file"
)
OTHER_CONTENT: Final = LocalizedText(
    "files.put_back.other_content",
    "The restored copy holds other content than was recorded",
)
UNREADABLE: Final = LocalizedText(
    "files.put_back.unreadable", "The copy or the storage could not be read or written"
)
NOT_BAD: Final = LocalizedText(
    "files.put_back.not_bad", "This file isn't missing or damaged any more"
)
ORIGINAL: Final = LocalizedText(
    "files.put_back.original",
    "This is a file of the old application: its original is never replaced",
)
REFUSALS: Final = (
    NO_COPY,
    ELSEWHERE,
    NOT_IN_COPY,
    OTHER_CONTENT,
    UNREADABLE,
    NOT_BAD,
    ORIGINAL,
)


class RestoredCopy:
    """A restored copy of one storage: ``open`` and nothing else."""

    def __init__(self, root: Path) -> None:
        self._disk = LocalDiskStorageProvider(root)
        #: The day the copy was made, for the health page.
        self.since: date = datetime.fromtimestamp(root.stat().st_mtime, UTC).date()

    def open(self, key: str) -> IO[bytes]:
        return self._disk.open(key)


_COPIES: dict[str, RestoredCopy] = {}
#: Named at start and not there.
_ABSENT: set[str] = set()


def name_restored_copy(storage_code: str, root: Path, *, beside: Path) -> None:
    """Say at start where the restored copy of one storage is mounted.
    ``beside`` is the live directory, which the copy may not be in or around."""
    copy, live = root.resolve(), beside.resolve()
    if copy.is_relative_to(live) or live.is_relative_to(copy):
        raise ValueError("the restored copy and the storage must be apart")
    if not copy.is_dir():
        # taken away and still named: no copy, and the application starts
        _ABSENT.add(storage_code)
        return
    _COPIES[storage_code] = RestoredCopy(copy)


def restored_copy(storage_code: str) -> RestoredCopy | None:
    return _COPIES.get(storage_code)


def absent_copies() -> list[str]:
    return sorted(_ABSENT)


def named_copies() -> list[tuple[str, date]]:
    return [(code, copy.since) for code, copy in sorted(_COPIES.items())]


def _read_copy(copy: RestoredCopy, target: StoredObjectRef) -> IO[bytes]:
    """The whole file of the copy, proven to be the recorded content."""
    digest, size = hashlib.sha256(), 0
    spool = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        stream = copy.open(target.storage_key)
        try:
            while size <= target.size_bytes and (chunk := stream.read(_CHUNK)):
                size += len(chunk)
                digest.update(chunk)
                spool.write(chunk)
        finally:
            stream.close()
        if (
            size != target.size_bytes
            or f"sha256:{digest.hexdigest()}" != target.checksum_sha256
        ):
            raise ActionRefused(OTHER_CONTENT)
    except BaseException as exc:
        spool.close()
        if isinstance(exc, ObjectMissing):
            raise ActionRefused(NOT_IN_COPY) from exc
        if isinstance(exc, (StorageError, OSError)):
            raise ActionRefused(UNREADABLE) from exc
        raise
    spool.seek(0)
    return spool  # type: ignore[return-value]


def put_back(db: Session, scope: TenantScope, file_id: UUID) -> Found | None:
    """Write the recorded content of one missing or damaged file back at its
    key, and answer what a read of it then shows; ``None``: swapped in and not
    read back, so nothing is refused (the row of the bytes set aside stays) and
    the file keeps its mark until a check."""
    now = datetime.now(UTC)
    target = reconciliation_target(db, scope=scope, file_id=file_id)
    if target.state not in BAD_STATES:
        raise ActionRefused(NOT_BAD)
    copy = restored_copy(target.provider_code)
    if copy is None:
        raise ActionRefused(NO_COPY)
    try:
        provider = installed_provider(target.provider_code)
    except StorageNotInstalled as exc:
        raise ActionRefused(UNREADABLE) from exc
    if not isinstance(provider, LocalDiskStorageProvider):
        raise ActionRefused(ELSEWHERE)
    try:
        _require_own_content(scope, target)
    except (ForeignScopeFile, IntegrityMismatch) as exc:
        raise ActionRefused(NOT_IN_COPY) from exc
    content = _read_copy(copy, target)
    swapped = False
    try:
        # Only now the row is locked and looked at again: a removal at the same
        # moment waits, or has won and nothing comes back.
        stored = db.scalar(
            select(TenantStoredFile)
            .where(
                TenantStoredFile.tenant_id == scope.tenant_id,
                TenantStoredFile.id == file_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            stored is None
            or stored.state not in BAD_STATES
            or stored.deleted_at is not None
        ):
            raise ActionRefused(NOT_BAD)
        try:
            there = examine_object(provider, scope=scope, target=target)
            if there is Found.MISSING:
                provider.put(  # never overwrites
                    target.storage_key,
                    content,
                    content_type=target.detected_media_type,
                    size_bytes=target.size_bytes,
                    checksum_sha256=target.checksum_sha256,
                )
            elif there is Found.DAMAGED:
                if target.taken_over:
                    raise ActionRefused(ORIGINAL)
                aside = f"{scope_prefix(scope)}aside-{uuid4()}"
                provider.replace_damaged(
                    target.storage_key,
                    content,
                    aside_key=aside,
                    size_bytes=target.size_bytes,
                    checksum_sha256=target.checksum_sha256,
                )
                swapped = True
                db.add(
                    TenantRemovedObject(
                        id=uuid4(),
                        tenant_id=scope.tenant_id,
                        file_id=file_id,
                        provider_code=target.provider_code,
                        storage_key=aside,
                        use_code=stored.use_code,
                    )
                )
            after = examine_object(provider, scope=scope, target=target)
        except StorageError as exc:
            if not swapped:
                raise ActionRefused(UNREADABLE) from exc
            return None
    finally:
        content.close()
    record_check(db, target=target, found=after, now=now)
    return after


def record_put_back(
    db: Session, scope: TenantScope, file_id: UUID, actor_id: str, found: Found | None
) -> None:
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action=PUT_BACK_ACTION,
        entity_type="files.file",
        entity_id=str(file_id),
        details={"found": str(found) if found else "put back, not yet read back"},
    )


__all__ = [
    "PUT_BACK_ACTION",
    "REFUSALS",
    "RestoredCopy",
    "absent_copies",
    "name_restored_copy",
    "named_copies",
    "put_back",
    "record_put_back",
    "restored_copy",
]
