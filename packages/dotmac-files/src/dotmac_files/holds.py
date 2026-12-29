"""Keep a file from deletion until someone releases the hold.

A file may carry several holds; all must be released. Who may place or release
one is the calling module's decision. No function commits or rolls back.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.contracts import FileError, FileHold, FileState, InvalidFileState
from dotmac_files.models import PlatformFileHold, TenantFileHold
from dotmac_files.service import _load

_Hold = TenantFileHold | PlatformFileHold


def _view(hold: _Hold) -> FileHold:
    return FileHold(
        hold_id=hold.id,
        file_id=hold.file_id,
        reason=hold.reason,
        placed_by=hold.placed_by,
        placed_at=hold.placed_at,
        released_by=hold.released_by,
        released_at=hold.released_at,
    )


def place_hold(
    db: Session,
    *,
    scope: Scope,
    file_id: UUID,
    reason: str,
    placed_by: UUID,
    now: datetime,
) -> FileHold:
    """Hold a file. Refused once its deletion has been requested."""
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise FileError("a hold needs a reason of 1 to 500 characters")
    stored = _load(db, scope=scope, file_id=file_id, lock=True)
    if stored.state in {FileState.DELETION_PENDING, FileState.PURGED}:
        raise InvalidFileState(f"file {file_id} is {stored.state}; too late to hold")
    values = {
        "file_id": file_id,
        "reason": reason,
        "placed_by": placed_by,
        "placed_at": now,
    }
    hold: _Hold = (
        TenantFileHold(tenant_id=scope.tenant_id, **values)
        if isinstance(scope, TenantScope)
        else PlatformFileHold(**values)
    )
    db.add(hold)
    db.flush()
    return _view(hold)


def release_hold(
    db: Session,
    *,
    scope: Scope,
    hold_id: UUID,
    released_by: UUID,
    now: datetime,
) -> FileHold | None:
    """Release one hold; ``None`` when this scope has no such active hold."""
    hold: _Hold | None
    if isinstance(scope, TenantScope):
        hold = db.scalars(
            select(TenantFileHold)
            .where(
                TenantFileHold.tenant_id == scope.tenant_id,
                TenantFileHold.id == hold_id,
                TenantFileHold.released_at.is_(None),
            )
            .with_for_update()
        ).one_or_none()
    elif isinstance(scope, PlatformScope):
        hold = db.scalars(
            select(PlatformFileHold)
            .where(
                PlatformFileHold.id == hold_id,
                PlatformFileHold.released_at.is_(None),
            )
            .with_for_update()
        ).one_or_none()
    else:
        raise TypeError(f"unsupported file scope {type(scope).__name__}")
    if hold is None:
        return None
    hold.released_by = released_by
    hold.released_at = now
    db.flush()
    return _view(hold)


def list_holds(db: Session, *, scope: Scope, file_id: UUID) -> tuple[FileHold, ...]:
    """Every hold ever placed on the file, oldest first."""
    if isinstance(scope, TenantScope):
        rows: list[_Hold] = list(
            db.scalars(
                select(TenantFileHold)
                .where(
                    TenantFileHold.tenant_id == scope.tenant_id,
                    TenantFileHold.file_id == file_id,
                )
                .order_by(TenantFileHold.placed_at, TenantFileHold.id)
            )
        )
    else:
        rows = list(
            db.scalars(
                select(PlatformFileHold)
                .where(PlatformFileHold.file_id == file_id)
                .order_by(PlatformFileHold.placed_at, PlatformFileHold.id)
            )
        )
    return tuple(_view(row) for row in rows)


__all__ = ["list_holds", "place_hold", "release_hold"]
