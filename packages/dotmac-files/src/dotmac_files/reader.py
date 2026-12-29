"""Give a module the bytes of files of one declared purpose.

``file_read_targets`` is the database phase: it refuses a file of another
organisation or another purpose. ``read_files`` is the storage phase: every file
is verified, and the total size is checked before any byte is read. Who may ask
is the calling module's decision.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from uuid import UUID

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_files.contracts import (
    ForeignScopeFile,
    ReadLimitExceeded,
    StoredObjectRef,
    VerifiedFile,
    WrongFileUse,
)
from dotmac_files.physical import MAX_VERIFIED_READ_BYTES, read_verified
from dotmac_files.providers import StorageProvider
from dotmac_files.service import get_file, verified_read_target
from dotmac_files.uses import get_file_use, media_types, require_scope


def file_read_targets(
    db: Session, *, scope: Scope, use_code: str, file_ids: Sequence[str | UUID]
) -> tuple[StoredObjectRef, ...]:
    """Targets for these files of ``use_code``, in the order asked."""
    require_scope(get_file_use(use_code), scope)
    targets = []
    for file_id in file_ids:
        target = verified_read_target(db, scope=scope, file_ref=file_id)
        if get_file(db, scope=scope, file_id=target.id).use_code != use_code:
            raise WrongFileUse(f"file {target.id} is not a {use_code} file")
        targets.append(target)
    return tuple(targets)


def read_files(
    providers: Iterable[StorageProvider],
    *,
    scope: Scope,
    use_code: str,
    targets: Sequence[StoredObjectRef],
    max_total_bytes: int = MAX_VERIFIED_READ_BYTES,
    max_file_bytes: int = MAX_VERIFIED_READ_BYTES,
) -> tuple[VerifiedFile, ...]:
    """The verified bytes. No database: end the transaction before calling."""
    use = get_file_use(use_code)
    require_scope(use, scope)
    if not 1 <= max_total_bytes <= MAX_VERIFIED_READ_BYTES:
        raise ValueError(f"max_total_bytes is 1 to {MAX_VERIFIED_READ_BYTES}")
    if sum(target.size_bytes for target in targets) > max_total_bytes:
        raise ReadLimitExceeded(f"files exceed the {max_total_bytes}-byte limit")
    by_code = {provider.code: provider for provider in providers}
    for target in targets:
        if target.scope != scope:
            raise ForeignScopeFile("file does not belong to the requested scope")
    return tuple(
        read_verified(
            by_code[target.provider_code],
            scope=scope,
            target=target,
            limit=min(max_file_bytes, max_total_bytes),
            allowed_media_types=media_types(use.permitted),
        )
        for target in targets
    )


__all__ = ["file_read_targets", "read_files"]
