"""Record a file an application already stores, without moving it.

Two phases like an upload: ``fingerprint_existing`` reads the object (no
database), then ``take_over_file`` records the row. The identity is derived from
the scope, provider and key, so running it again returns the same row, and an
object that changed in between is refused. The bytes are never copied or
deleted, not even when the row is later purged.
"""

from __future__ import annotations

from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_files.contracts import ExistingObject, PreparedFile
from dotmac_files.physical import _require_foreign_key, _safe_filename, scope_prefix
from dotmac_files.service import stage_file


def take_over_file(
    db: Session,
    *,
    scope: Scope,
    existing: ExistingObject,
    original_filename: str,
    use_code: str | None = None,
    uploaded_by: UUID | None = None,
) -> UUID:
    """Record the fingerprinted object in the caller's transaction."""
    _require_foreign_key(existing.storage_key)
    identity = "\n".join(
        (scope_prefix(scope), existing.provider_code, existing.storage_key)
    )
    prepared = PreparedFile(
        id=uuid5(NAMESPACE_URL, identity),
        scope=scope,
        provider_code=existing.provider_code,
        storage_key=existing.storage_key,
        original_filename=_safe_filename(original_filename),
        size_bytes=existing.size_bytes,
        declared_media_type=existing.detected_media_type,
        detected_media_type=existing.detected_media_type,
        checksum_sha256=existing.checksum_sha256,
        uploaded_by=uploaded_by,
        use_code=use_code,
        taken_over=True,
    )
    return stage_file(db, prepared=prepared).id


__all__ = ["take_over_file"]
