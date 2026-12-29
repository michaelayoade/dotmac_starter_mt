"""A small file store bound to one declared use.

A module that needs "save this file, read it back checked" declares a
``FileUse`` and the application passes ``DeclaredFileStore(provider, use_code)``
to it. The class fits such a module's own interface by shape, so neither imports
the other. It adds no rules of its own: types, limits, content checks and the
tenant-only rule all come from the declaration and its settings.

``upload`` writes the object (no database), ``stage`` records the row in the
caller's transaction and ``save`` runs both. A read is ``read_target``
(database), then ``read_checked`` (storage).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_files.contracts import (
    FileHold,
    FilePolicy,
    PreparedFile,
    StoredObjectRef,
    VerifiedFile,
    WrongFileUse,
)
from dotmac_files.holds import place_hold
from dotmac_files.physical import prepare_upload, read_verified
from dotmac_files.providers import StorageProvider
from dotmac_files.service import (
    get_file,
    request_deletion,
    stage_file,
    verified_read_target,
)
from dotmac_files.uses import (
    file_policy,
    get_file_use,
    media_types,
    require_scope,
)


class DeclaredFileStore:
    """Save and read checked files of one declared use."""

    def __init__(self, provider: StorageProvider, use_code: str) -> None:
        self._provider = provider
        self._use_code = use_code

    def policy(
        self, db: Session, *, scope: Scope, max_bytes: int | None = None
    ) -> FilePolicy:
        """The policy in force; ``max_bytes`` is a caller's own limit."""
        policy = file_policy(db, scope=scope, use_code=self._use_code)
        if max_bytes is None:
            return policy
        ceiling = get_file_use(self._use_code).max_bytes_ceiling
        if type(max_bytes) is not int or not 1 <= max_bytes <= ceiling:
            raise ValueError(f"the size limit must be from 1 to {ceiling} bytes")
        return replace(policy, max_bytes=max_bytes)

    def upload(
        self,
        *,
        scope: Scope,
        policy: FilePolicy,
        filename: str,
        media_type: str,
        chunks: Iterable[bytes],
    ) -> PreparedFile:
        """Phase one: check the bytes and store the object. No database."""
        require_scope(get_file_use(self._use_code), scope)
        return prepare_upload(
            self._provider,
            scope=scope,
            policy=policy,
            original_filename=filename,
            declared_media_type=media_type,
            chunks=chunks,
        )

    def stage(self, db: Session, prepared: PreparedFile) -> UUID:
        """Phase two: record the file row in the caller's transaction."""
        require_scope(get_file_use(self._use_code), prepared.scope)
        return stage_file(db, prepared=prepared).id

    def save(
        self,
        db: Session,
        *,
        scope: Scope,
        filename: str,
        media_type: str,
        chunks: Iterable[bytes],
        max_bytes: int | None = None,
    ) -> UUID:
        """Both phases. Returns the file id."""
        prepared = self.upload(
            scope=scope,
            policy=self.policy(db, scope=scope, max_bytes=max_bytes),
            filename=filename,
            media_type=media_type,
            chunks=chunks,
        )
        return self.stage(db, prepared)

    def read_target(
        self, db: Session, *, scope: Scope, file_ref: str | UUID
    ) -> StoredObjectRef:
        """Database phase of a checked read of a file of this use; end the
        transaction before the next."""
        require_scope(get_file_use(self._use_code), scope)
        target = verified_read_target(db, scope=scope, file_ref=file_ref)
        if get_file(db, scope=scope, file_id=target.id).use_code != self._use_code:
            raise WrongFileUse(f"file {target.id} is not a {self._use_code} file")
        return target

    def hold(
        self,
        db: Session,
        *,
        scope: Scope,
        file_id: UUID,
        reason: str,
        placed_by: UUID,
        now: datetime,
    ) -> FileHold:
        """Keep a file of this use from deletion, as ``place_hold`` does."""
        require_scope(get_file_use(self._use_code), scope)
        if get_file(db, scope=scope, file_id=file_id).use_code != self._use_code:
            raise WrongFileUse(f"file {file_id} is not a {self._use_code} file")
        return place_hold(
            db,
            scope=scope,
            file_id=file_id,
            reason=reason,
            placed_by=placed_by,
            now=now,
        )

    def discard(
        self, db: Session, *, scope: Scope, file_ref: str | UUID, now: datetime
    ) -> None:
        """Mark a file of this use for deletion; ``FileInUse``/``FileHeld`` refuse."""
        require_scope(get_file_use(self._use_code), scope)
        file_id = file_ref if isinstance(file_ref, UUID) else UUID(file_ref)
        if get_file(db, scope=scope, file_id=file_id).use_code != self._use_code:
            raise WrongFileUse(f"file {file_id} is not a {self._use_code} file")
        request_deletion(db, scope=scope, file_id=file_id, now=now)

    def read_checked(self, *, scope: Scope, target: StoredObjectRef) -> VerifiedFile:
        """Storage phase: bytes proved to be the row's file, of a permitted type.

        The permitted types, not the currently chosen ones, so narrowing a
        setting does not make stored files unreadable.
        """
        use = get_file_use(self._use_code)
        require_scope(use, scope)
        return read_verified(
            self._provider,
            scope=scope,
            target=target,
            limit=use.max_bytes_ceiling,
            allowed_media_types=media_types(use.permitted),
        )


__all__ = ["DeclaredFileStore"]
