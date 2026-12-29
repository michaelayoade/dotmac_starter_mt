"""One metadata writer shared by explicit tenant and platform file planes.

Provider I/O lives in :mod:`dotmac_files.physical`, which is persistence-free.
This module performs only database phases: stage immutable metadata, prepare an
authorized object target, and record deletion or reconciliation outcomes.  The
required kernel ``Scope`` selects one of two structurally separate tables;
there is no nullable tenant and no sentinel value.

No function commits or rolls back, and this module constructs no engine or
session factory: the caller owns the outer transaction and passes its own
``Session``. Conflict isolation comes from the engine-free
``dotmac_kernel.transactions``, imported at module scope precisely because that
surface does not build the kernel reference assembly's database runtime -- which
is the whole reason it exists, and why this import no longer has to be deferred
into the function body.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event, write_platform_audit_event
from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.recycle_bin import any_row_including_deleted
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_files.contracts import (
    FileHeld,
    FileInUse,
    FileState,
    Found,
    InvalidFileState,
    NotTheUploader,
    PreparedFile,
    PreparedFileConflict,
    RetainedOriginal,
    StaleObjectRef,
    StoredFileNotFound,
    StoredObjectRef,
    UploaderUnknown,
)
from dotmac_files.models import (
    PlatformFileHold,
    PlatformFileLink,
    PlatformStoredFile,
    TenantFileHold,
    TenantFileLink,
    TenantStoredFile,
)
from dotmac_files.physical import parse_file_ref, scope_prefix, validate_provider_code
from dotmac_files.providers import ObjectInfo, StorageBoundaryViolation

ORIGINAL_RETAINED_ACTION: Final = "files.file.original_retained"

StoredFileRecord = TenantStoredFile | PlatformStoredFile
FileLinkRecord = TenantFileLink | PlatformFileLink


def stage_file(db: Session, *, prepared: PreparedFile) -> StoredFileRecord:
    """Idempotently stage metadata in the caller's existing transaction."""
    existing = _find_prepared(db, prepared=prepared)
    if existing is not None:
        return _require_same_prepared(existing, prepared=prepared)

    stored = _new_stored_file(prepared)
    try:
        with conflict_savepoint(db):
            db.add(stored)
            db.flush()
    except IntegrityError as exc:
        existing = _find_prepared(db, prepared=prepared)
        if existing is None:
            raise PreparedFileConflict(
                f"file identity {prepared.id} conflicts outside its declared scope"
            ) from exc
        return _require_same_prepared(existing, prepared=prepared)
    return stored


def _new_stored_file(prepared: PreparedFile) -> StoredFileRecord:
    values = {
        "id": prepared.id,
        "provider_code": prepared.provider_code,
        "storage_key": prepared.storage_key,
        "original_filename": prepared.original_filename,
        "uploaded_by": prepared.uploaded_by,
        "size_bytes": prepared.size_bytes,
        "declared_media_type": prepared.declared_media_type,
        "detected_media_type": prepared.detected_media_type,
        "checksum_sha256": prepared.checksum_sha256,
        "state": str(FileState.AVAILABLE),
        "missing_observed_at": None,
        "deletion_requested_at": None,
        "purged_at": None,
        "use_code": prepared.use_code,
        "taken_over_at": func.now() if prepared.taken_over else None,
    }
    if isinstance(prepared.scope, TenantScope):
        return TenantStoredFile(tenant_id=prepared.scope.tenant_id, **values)
    if isinstance(prepared.scope, PlatformScope):
        return PlatformStoredFile(**values)
    raise TypeError(f"unsupported file scope {type(prepared.scope).__name__}")


def _find_prepared(db: Session, *, prepared: PreparedFile) -> StoredFileRecord | None:
    if isinstance(prepared.scope, TenantScope):
        return db.scalars(
            select(TenantStoredFile).where(
                TenantStoredFile.tenant_id == prepared.scope.tenant_id,
                TenantStoredFile.id == prepared.id,
            )
        ).one_or_none()
    if isinstance(prepared.scope, PlatformScope):
        return db.scalars(
            select(PlatformStoredFile).where(PlatformStoredFile.id == prepared.id)
        ).one_or_none()
    raise TypeError(f"unsupported file scope {type(prepared.scope).__name__}")


def _require_same_prepared(
    stored: StoredFileRecord, *, prepared: PreparedFile
) -> StoredFileRecord:
    immutable = (
        "provider_code",
        "storage_key",
        "original_filename",
        "size_bytes",
        "declared_media_type",
        "detected_media_type",
        "checksum_sha256",
        "uploaded_by",
        "use_code",
    )
    mismatches = [
        name for name in immutable if getattr(stored, name) != getattr(prepared, name)
    ]
    if (stored.taken_over_at is not None) != prepared.taken_over:
        mismatches.append("taken_over")
    if mismatches:
        raise PreparedFileConflict(
            f"file identity {prepared.id} was reused with different "
            f"immutable metadata: {', '.join(mismatches)}"
        )
    if stored.state != FileState.AVAILABLE:
        raise PreparedFileConflict(
            f"file identity {prepared.id} cannot be staged from lifecycle "
            f"state {stored.state!r}"
        )
    return stored


def _load(db: Session, *, scope: Scope, file_id: UUID, lock: bool) -> StoredFileRecord:
    stored: StoredFileRecord | None
    if isinstance(scope, TenantScope):
        tenant_query = select(TenantStoredFile).where(
            TenantStoredFile.tenant_id == scope.tenant_id,
            TenantStoredFile.id == file_id,
        )
        if lock:
            tenant_query = tenant_query.with_for_update().execution_options(
                populate_existing=True
            )
        stored = db.scalars(tenant_query).one_or_none()
        scope_name = f"tenant {scope.tenant_id}"
    elif isinstance(scope, PlatformScope):
        platform_query = select(PlatformStoredFile).where(
            PlatformStoredFile.id == file_id
        )
        if lock:
            platform_query = platform_query.with_for_update().execution_options(
                populate_existing=True
            )
        stored = db.scalars(platform_query).one_or_none()
        scope_name = "platform"
    else:
        raise TypeError(f"unsupported file scope {type(scope).__name__}")
    if stored is None:
        raise StoredFileNotFound(f"no file {file_id} in {scope_name} scope")
    return stored


def get_file(db: Session, *, scope: Scope, file_id: UUID) -> StoredFileRecord:
    """Return metadata from the explicitly named security plane."""
    return _load(db, scope=scope, file_id=file_id, lock=False)


def require_uploader(
    db: Session, *, scope: Scope, file_id: UUID, person_id: UUID
) -> None:
    """Refuse unless ``person_id`` is the recorded uploader of this file.

    ``person_id`` must be the caller's authenticated person, never a value taken
    from a request. A file with no recorded uploader is refused.
    """
    stored = get_file(db, scope=scope, file_id=file_id)
    if stored.uploaded_by is None:
        raise UploaderUnknown(f"file {file_id} has no recorded uploader")
    if stored.uploaded_by != person_id:
        raise NotTheUploader(f"file {file_id} was uploaded by someone else")


def download_target(db: Session, *, scope: Scope, file_id: UUID) -> StoredObjectRef:
    """Read an immutable target to hand off after the DB transaction ends."""
    stored = get_file(db, scope=scope, file_id=file_id)
    if stored.state != FileState.AVAILABLE:
        raise InvalidFileState(f"file {file_id} is {stored.state}, not available")
    return _object_ref(stored, scope=scope)


def verified_read_target(
    db: Session, *, scope: Scope, file_ref: str | UUID
) -> StoredObjectRef:
    """Database phase of a scoped verified read.

    Refuses a non-UUID or path-like reference before any query; another scope's
    file id is simply not found in this scope. Hand the result to
    ``physical.read_verified`` after the transaction has ended.
    """
    return download_target(db, scope=scope, file_id=parse_file_ref(file_ref))


def active_links(
    db: Session, *, scope: Scope, file_id: UUID
) -> tuple[FileLinkRecord, ...]:
    """Every unreleased link holding ``file_id``, earlier versions included:
    current links first, oldest first."""
    model: Any
    if isinstance(scope, TenantScope):
        model = TenantFileLink
        query = select(model).where(model.tenant_id == scope.tenant_id)
    elif isinstance(scope, PlatformScope):
        model = PlatformFileLink
        query = select(model)
    else:
        raise TypeError(f"unsupported file scope {type(scope).__name__}")
    query = (
        query.where(model.file_id == file_id, model.released_at.is_(None))
        .order_by(model.superseded_at.is_not(None), model.linked_at, model.id)
        .execution_options(populate_existing=True)
    )
    return tuple(db.scalars(query))


def active_link(db: Session, *, scope: Scope, file_id: UUID) -> FileLinkRecord | None:
    """One link that holds ``file_id``, or None when nothing does."""
    links = active_links(db, scope=scope, file_id=file_id)
    return links[0] if links else None


def has_active_hold(db: Session, *, scope: Scope, file_id: UUID) -> bool:
    if isinstance(scope, TenantScope):
        query = select(TenantFileHold.id).where(
            TenantFileHold.tenant_id == scope.tenant_id,
            TenantFileHold.file_id == file_id,
            TenantFileHold.released_at.is_(None),
        )
    elif isinstance(scope, PlatformScope):
        query = select(PlatformFileHold.id).where(
            PlatformFileHold.file_id == file_id,
            PlatformFileHold.released_at.is_(None),
        )
    else:
        raise TypeError(f"unsupported file scope {type(scope).__name__}")
    return db.scalars(query.limit(1)).first() is not None


def request_deletion(
    db: Session, *, scope: Scope, file_id: UUID, now: datetime
) -> StoredFileRecord:
    """Record deletion intent; physical deletion happens after this transaction.

    Refused (``FileInUse``) while a record still uses the file and (``FileHeld``)
    while a hold keeps it. The row lock serializes this with ``attach_file`` and
    ``place_hold``.
    """
    stored = _load(db, scope=scope, file_id=file_id, lock=True)
    if stored.state == FileState.PURGED:
        return stored
    if stored.state != FileState.DELETION_PENDING:
        if active_link(db, scope=scope, file_id=file_id) is not None:
            raise FileInUse(f"file {file_id} is in use and cannot be deleted")
        if has_active_hold(db, scope=scope, file_id=file_id):
            raise FileHeld(f"file {file_id} is held and cannot be deleted")
        stored.state = str(FileState.DELETION_PENDING)
        stored.deletion_requested_at = now
        db.flush()
    return stored


def deletion_target(db: Session, *, scope: Scope, file_id: UUID) -> StoredObjectRef:
    """Read a committed deletion target for an external worker."""
    stored = _load(db, scope=scope, file_id=file_id, lock=False)
    if stored.state == FileState.PURGED:
        return _object_ref(stored, scope=scope)
    if stored.state != FileState.DELETION_PENDING:
        raise InvalidFileState(
            f"file {file_id} must be deletion_pending before physical purge"
        )
    return _object_ref(stored, scope=scope)


def finalize_purge(
    db: Session, *, target: StoredObjectRef, now: datetime
) -> StoredFileRecord:
    """Record a successful provider deletion in a new DB transaction."""
    stored = _load(db, scope=target.scope, file_id=target.id, lock=True)
    _require_current_target(stored, target=target)
    if stored.state == FileState.PURGED:
        return stored
    if stored.state != FileState.DELETION_PENDING:
        raise InvalidFileState(
            f"file {target.id} is no longer pending physical deletion"
        )
    stored.state = str(FileState.PURGED)
    stored.purged_at = now
    stored.missing_observed_at = None
    # A name can say what was in the file.
    stored.original_filename = ""
    if isinstance(stored, TenantStoredFile) and stored.lost_at is not None:
        stored.lost_reason = ""
    db.flush()
    if stored.taken_over_at is not None:
        _audit_retained(db, target=target)
    return stored


def _audit_retained(db: Session, *, target: StoredObjectRef) -> None:
    """Say in the trail that the record is purged but the original still exists."""
    details: dict[str, object] = {
        "original_retained": True,
        "provider_code": target.provider_code,
        "storage_key": target.storage_key,
    }
    if isinstance(target.scope, TenantScope):
        write_audit_event(
            db,
            tenant_id=target.scope.tenant_id,
            actor_type="system",
            actor_id="files",
            action=ORIGINAL_RETAINED_ACTION,
            entity_type="files.file",
            entity_id=str(target.id),
            details=details,
        )
    else:
        write_platform_audit_event(
            db,
            actor_admin_id=None,
            action=ORIGINAL_RETAINED_ACTION,
            entity_type="files.file",
            entity_id=str(target.id),
            details=details,
        )


def retained_originals(db: Session, *, scope: Scope) -> tuple[RetainedOriginal, ...]:
    """Every purged record whose original object Starter left in place."""
    stored: Any = (
        TenantStoredFile if isinstance(scope, TenantScope) else PlatformStoredFile
    )
    query = select(stored.id, stored.provider_code, stored.storage_key).where(
        stored.state == FileState.PURGED, stored.taken_over_at.is_not(None)
    )
    if isinstance(scope, TenantScope):
        query = query.where(stored.tenant_id == scope.tenant_id)
    return tuple(
        RetainedOriginal(file_id, provider_code, storage_key)
        for file_id, provider_code, storage_key in db.execute(
            query.order_by(stored.purged_at, stored.id)
        )
    )


def reconciliation_target(
    db: Session, *, scope: Scope, file_id: UUID
) -> StoredObjectRef:
    """Read a target whose presence may be observed out of transaction."""
    stored = _load(db, scope=scope, file_id=file_id, lock=False)
    current = FileState(stored.state)
    if current in {FileState.DELETION_PENDING, FileState.PURGED}:
        raise InvalidFileState(f"file {file_id} is {current}, not reconcilable")
    return _object_ref(stored, scope=scope)


def record_presence(
    db: Session, *, target: StoredObjectRef, exists: bool, now: datetime
) -> FileState:
    """Record an observation without overriding a concurrent deletion."""
    stored = _load(db, scope=target.scope, file_id=target.id, lock=True)
    _require_current_target(stored, target=target)
    current = FileState(stored.state)
    if current in {FileState.DELETION_PENDING, FileState.PURGED}:
        return current
    if exists and current is FileState.DAMAGED:
        return current  # being there doesn't make its bytes right
    if exists:
        stored.state = str(FileState.AVAILABLE)
        stored.missing_observed_at = None
    else:
        stored.state = str(FileState.MISSING)
        if stored.missing_observed_at is None:
            stored.missing_observed_at = now
    db.flush()
    return FileState(stored.state)


def record_check(
    db: Session, *, target: StoredObjectRef, found: Found, now: datetime
) -> FileState:
    """Record what a full read of one organisation file showed. A file removed
    or being removed meanwhile is left alone. A good one is available again,
    whatever had been said of it."""
    if not isinstance(target.scope, TenantScope):
        raise TypeError("only organisation files are checked")
    stored = _load(db, scope=target.scope, file_id=target.id, lock=True)
    assert isinstance(stored, TenantStoredFile)
    _require_current_target(stored, target=target)
    current = FileState(stored.state)
    if current in {FileState.DELETION_PENDING, FileState.PURGED}:
        return current
    stored.checked_at = stored.tried_at = now
    if found is Found.GOOD:
        stored.state = str(FileState.AVAILABLE)
        stored.missing_observed_at = None
        stored.lost_at = stored.lost_by = stored.lost_reason = None
    else:
        stored.state = str(
            FileState.MISSING if found is Found.MISSING else FileState.DAMAGED
        )
        if stored.missing_observed_at is None:
            stored.missing_observed_at = now
    db.flush()
    return FileState(stored.state)


def find_orphan_keys(
    db: Session,
    *,
    scope: Scope,
    provider_code: str,
    observations: tuple[ObjectInfo, ...],
    older_than: datetime,
) -> tuple[str, ...]:
    """Decide which observed keys are old and unreferenced; perform no I/O."""
    validate_provider_code(provider_code)
    prefix = scope_prefix(scope)
    if isinstance(scope, TenantScope):
        query = select(TenantStoredFile.storage_key).where(
            TenantStoredFile.tenant_id == scope.tenant_id,
            TenantStoredFile.provider_code == provider_code,
        )
    elif isinstance(scope, PlatformScope):
        query = select(PlatformStoredFile.storage_key).where(
            PlatformStoredFile.provider_code == provider_code
        )
    else:
        raise TypeError(f"unsupported file scope {type(scope).__name__}")
    known = set(db.scalars(query))
    hidden = db.get_bind().dialect.name == "postgresql"
    orphans: list[str] = []
    for observed in observations:
        if not observed.key.startswith(prefix):
            raise StorageBoundaryViolation(
                f"provider {provider_code!r} returned an object outside "
                "the requested scope prefix"
            )
        if observed.key not in known and observed.last_modified < older_than:
            # A file in the recycle bin is hidden from the query above.
            if hidden and isinstance(scope, TenantScope):
                if _has_row(db, scope.tenant_id, provider_code, observed.key):
                    continue
            orphans.append(observed.key)
    return tuple(orphans)


def _has_row(db: Session, tenant_id: UUID, provider_code: str, key: str) -> bool:
    """Whether any file row, deleted ones included, names this object."""
    return any_row_including_deleted(
        db,
        select(TenantStoredFile.id).where(
            TenantStoredFile.tenant_id == tenant_id,
            TenantStoredFile.provider_code == provider_code,
            TenantStoredFile.storage_key == key,
        ),
    )


def _object_ref(stored: StoredFileRecord, *, scope: Scope) -> StoredObjectRef:
    return StoredObjectRef(
        id=stored.id,
        scope=scope,
        provider_code=stored.provider_code,
        storage_key=stored.storage_key,
        state=FileState(stored.state),
        original_filename=stored.original_filename,
        size_bytes=stored.size_bytes,
        detected_media_type=stored.detected_media_type,
        checksum_sha256=stored.checksum_sha256,
        taken_over=stored.taken_over_at is not None,
    )


def _require_current_target(
    stored: StoredFileRecord, *, target: StoredObjectRef
) -> None:
    if (
        stored.provider_code != target.provider_code
        or stored.storage_key != target.storage_key
    ):
        raise StaleObjectRef(
            f"stored object identity changed after target {target.id} was prepared"
        )


__all__ = [
    "StoredFileRecord",
    "active_link",
    "active_links",
    "deletion_target",
    "download_target",
    "finalize_purge",
    "find_orphan_keys",
    "get_file",
    "reconciliation_target",
    "retained_originals",
    "record_check",
    "record_presence",
    "request_deletion",
    "require_uploader",
    "stage_file",
    "verified_read_target",
]
