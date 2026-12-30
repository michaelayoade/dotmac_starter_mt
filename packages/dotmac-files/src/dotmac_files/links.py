"""Which record uses which file: attach, replace, list and release.

A file may belong to several records and is held until the last one lets go:
``request_deletion`` refuses while any link remains. Replacing a record's file
keeps the earlier version linked to that record. A business module calls these
in its own transaction and never writes the link tables itself.

Who may attach a file is that module's decision, and it matters: whoever may
see the record may see its file (`dotmac_files.access`). A module must not let
a person attach a file they neither uploaded nor may already see.

No function commits or rolls back.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_files.contracts import (
    FileAlreadyLinked,
    FileState,
    InvalidFileState,
    InvalidRecordRef,
    LinkedFile,
)
from dotmac_files.models import (
    PlatformFileLink,
    PlatformStoredFile,
    TenantFileLink,
    TenantStoredFile,
)
from dotmac_files.physical import _safe_filename
from dotmac_files.service import (
    FileLinkRecord,
    StoredFileRecord,
    _load,
    active_links,
)

_RECORD_TYPE = re.compile(r"[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}")


def linked_files(tenant_id: UUID) -> Any:
    """Which record holds or held which file: for `private_records`."""
    return select(
        TenantFileLink.file_id,
        TenantFileLink.record_type,
        TenantFileLink.record_id,
    ).where(TenantFileLink.tenant_id == tenant_id)


def _require_record_type(record_type: str) -> None:
    if not _RECORD_TYPE.fullmatch(record_type):
        raise InvalidRecordRef("record type must be lowercase 'module.record'")


def _view(link: FileLinkRecord, stored: StoredFileRecord) -> LinkedFile:
    return LinkedFile(
        link_id=link.id,
        file_id=link.file_id,
        record_type=link.record_type,
        record_id=link.record_id,
        # A purged file's name is gone, whatever a link called it.
        original_filename=(link.name or stored.original_filename)
        if stored.original_filename
        else "",
        size_bytes=stored.size_bytes,
        media_type=stored.detected_media_type,
        checksum_sha256=stored.checksum_sha256,
        linked_at=link.linked_at,
        released_at=link.released_at,
        linked_by=link.linked_by,
        superseded_at=link.superseded_at,
    )


def _is_for(link: FileLinkRecord, record_type: str, record_id: UUID) -> bool:
    return link.record_type == record_type and link.record_id == record_id


def _models(scope: Scope) -> tuple[Any, Any]:
    if isinstance(scope, TenantScope):
        return TenantFileLink, TenantStoredFile
    if isinstance(scope, PlatformScope):
        return PlatformFileLink, PlatformStoredFile
    raise TypeError(f"unsupported file scope {type(scope).__name__}")


def _record_rows(
    db: Session, *, scope: Scope, record_type: str, record_id: UUID
) -> list[tuple[Any, Any]]:
    """The record's unreleased links with their files, oldest first."""
    link, stored = _models(scope)
    on = stored.id == link.file_id
    if isinstance(scope, TenantScope):
        on = on & (stored.tenant_id == link.tenant_id)
    query = (
        select(link, stored)
        .join(stored, on)
        .where(
            link.record_type == record_type,
            link.record_id == record_id,
            link.released_at.is_(None),
        )
        .order_by(link.linked_at, link.id)
        .execution_options(populate_existing=True)
    )
    if isinstance(scope, TenantScope):
        query = query.where(link.tenant_id == scope.tenant_id)
    return [(row[0], row[1]) for row in db.execute(query).all()]


def _current_link(
    db: Session, *, scope: Scope, file_id: UUID, record_type: str, record_id: UUID
) -> FileLinkRecord | None:
    for link in active_links(db, scope=scope, file_id=file_id):
        if link.superseded_at is None and _is_for(link, record_type, record_id):
            return link
    return None


def _new_link(scope: Scope, **values: Any) -> FileLinkRecord:
    if isinstance(scope, TenantScope):
        return TenantFileLink(tenant_id=scope.tenant_id, **values)
    return PlatformFileLink(**values)


def _insert(db: Session, link: FileLinkRecord) -> None:
    try:
        with conflict_savepoint(db):
            db.add(link)
            db.flush()
    except IntegrityError as exc:
        raise FileAlreadyLinked(
            f"file {link.file_id} was attached to this record at the same time"
        ) from exc


def attach_file(
    db: Session,
    *,
    scope: Scope,
    file_id: UUID,
    record_type: str,
    record_id: UUID,
    now: datetime,
    shared: bool = False,
    name: str | None = None,
    linked_by: UUID | None = None,
) -> LinkedFile:
    """Record that one record uses one available file of this scope.

    Repeating the same attach returns the existing link. A file another record
    holds is refused unless the caller says ``shared=True``.
    """
    _require_record_type(record_type)
    if name is not None:
        name = _safe_filename(name)
    stored = _load(db, scope=scope, file_id=file_id, lock=True)
    held = _current_link(
        db,
        scope=scope,
        file_id=file_id,
        record_type=record_type,
        record_id=record_id,
    )
    if held is not None:
        return _view(held, stored)
    if not shared and any(
        not _is_for(link, record_type, record_id)
        for link in active_links(db, scope=scope, file_id=file_id)
    ):
        raise FileAlreadyLinked(f"file {file_id} is already used by another record")
    if stored.state != FileState.AVAILABLE:
        raise InvalidFileState(f"file {file_id} is {stored.state}, not available")
    link = _new_link(
        scope,
        id=uuid4(),
        file_id=file_id,
        record_type=record_type,
        record_id=record_id,
        linked_at=now,
        released_at=None,
        name=name,
        linked_by=linked_by,
    )
    _insert(db, link)
    return _view(link, stored)


def replace_file(
    db: Session,
    *,
    scope: Scope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    new_file_id: UUID,
    now: datetime,
    name: str | None = None,
    linked_by: UUID | None = None,
) -> LinkedFile:
    """Give the record a new version of one of its files.

    The new file must already be stored, so a refused or failed upload leaves
    the old one in place. The earlier version stays linked to the record and is
    kept until the record lets the file go. The new file must be one no other
    record holds.
    """
    _require_record_type(record_type)
    if name is not None:
        name = _safe_filename(name)
    # Both rows are locked in one order, so two replacements cannot deadlock.
    files = {
        one: _load(db, scope=scope, file_id=one, lock=True)
        for one in sorted({file_id, new_file_id})
    }
    old = _current_link(
        db,
        scope=scope,
        file_id=file_id,
        record_type=record_type,
        record_id=record_id,
    )
    if old is None:
        raise InvalidRecordRef("the record does not currently hold that file")
    stored = files[new_file_id]
    if new_file_id == file_id:
        return _view(old, stored)
    if stored.state != FileState.AVAILABLE:
        raise InvalidFileState(f"file {new_file_id} is {stored.state}, not available")
    if any(
        not _is_for(link, record_type, record_id) or link.superseded_at is None
        for link in active_links(db, scope=scope, file_id=new_file_id)
    ):
        raise FileAlreadyLinked(f"file {new_file_id} is already in use")
    old.superseded_at = now
    db.flush()
    link = _new_link(
        scope,
        id=uuid4(),
        file_id=new_file_id,
        record_type=record_type,
        record_id=record_id,
        linked_at=now,
        released_at=None,
        name=name,
        linked_by=linked_by,
        replaces_link_id=old.id,
    )
    _insert(db, link)
    return _view(link, stored)


def list_file_links(
    db: Session, *, scope: Scope, record_type: str, record_id: UUID
) -> tuple[LinkedFile, ...]:
    """The files one record currently uses, oldest first."""
    _require_record_type(record_type)
    return tuple(
        _view(link, stored)
        for link, stored in _record_rows(
            db, scope=scope, record_type=record_type, record_id=record_id
        )
        if link.superseded_at is None
    )


def _chain(rows: list[tuple[Any, Any]], current: Any) -> list[tuple[Any, Any]]:
    """``current`` and every earlier version behind it, newest first."""
    by_id = {link.id: (link, stored) for link, stored in rows}
    found: list[tuple[Any, Any]] = []
    step = by_id.get(current.id)
    while step is not None:
        found.append(step)
        step = by_id.pop(step[0].replaces_link_id, None)
    return found


def list_file_versions(
    db: Session,
    *,
    scope: Scope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
) -> tuple[LinkedFile, ...]:
    """The record's current file and its earlier versions, newest first; empty
    when ``file_id`` is not a current file of the record."""
    _require_record_type(record_type)
    rows = _record_rows(db, scope=scope, record_type=record_type, record_id=record_id)
    for link, _ in rows:
        if link.file_id == file_id and link.superseded_at is None:
            return tuple(_view(*one) for one in _chain(rows, link))
    return ()


def release_file_link(
    db: Session,
    *,
    scope: Scope,
    file_id: UUID,
    record_type: str,
    record_id: UUID,
    now: datetime | None = None,
) -> LinkedFile | None:
    """End this record's use of the file and of its earlier versions; ``None``
    when the record does not currently hold it.

    Another record's link is never touched. The view's ``earlier_file_ids``
    names the files that were let go with it. ``now`` defaults to the database
    transaction time.
    """
    _require_record_type(record_type)
    _load(db, scope=scope, file_id=file_id, lock=True)
    rows = _record_rows(db, scope=scope, record_type=record_type, record_id=record_id)
    for link, stored in rows:
        if link.file_id != file_id or link.superseded_at is not None:
            continue
        chain = _chain(rows, link)
        for one, _ in chain:
            one.released_at = func.now() if now is None else now
        db.flush()
        db.refresh(link)
        return _view(link, stored).with_earlier(
            tuple(one.file_id for one, _ in chain[1:])
        )
    return None


def records_with_content(
    db: Session, *, tenant_id: UUID, record_type: str, checksum_sha256: str
) -> set[UUID]:
    """The records of one kind that now hold a file of exactly this content.
    For a module asking about the files on its own records."""
    _require_record_type(record_type)
    return set(
        db.scalars(
            select(TenantFileLink.record_id)
            .join(
                TenantStoredFile,
                (TenantStoredFile.tenant_id == TenantFileLink.tenant_id)
                & (TenantStoredFile.id == TenantFileLink.file_id),
            )
            .where(
                TenantFileLink.tenant_id == tenant_id,
                TenantFileLink.record_type == record_type,
                TenantFileLink.released_at.is_(None),
                TenantStoredFile.checksum_sha256 == checksum_sha256,
            )
        )
    )


__all__ = [
    "attach_file",
    "list_file_links",
    "list_file_versions",
    "records_with_content",
    "release_file_link",
    "replace_file",
]
