"""Files a staff member adds to a record of their own, and takes away again
while it is a draft. The strict road of `outsiders.receive`: the type comes from
the bytes, no name is kept, limited per record and per hour. Staff see them
through the record like any of its files."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from functools import partial
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_relay import AttachmentContext
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.cleanup import (
    StorageNotInstalled,
    installed_provider,
    upload_provider,
)
from dotmac_files.contracts import UnsafeFile, VerifiedFile
from dotmac_files.links import attach_file, list_file_links, release_file_link
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_files.outsiders import OutsiderUse, outsider_use, receive
from dotmac_files.physical import read_verified
from dotmac_files.providers import StorageError, StorageProvider
from dotmac_files.service import active_links, get_file, verified_read_target
from dotmac_files.uses import media_types

_LOG = logging.getLogger(__name__)

#: A photo from a phone fits; an administrator may set up to 20 MB.
_MOST = 10 * 1024 * 1024
OWN_FILES = outsider_use(
    "files.own_record",
    "Files people add to their own records",
    max_bytes=_MOST,
    keeping_time=True,
)
#: Brought by the integrator from a record another application publishes
#: (``app_feed_file``). Staff see them with the record and don't take them away.
RECEIVED_FILES = outsider_use(
    "files.received",
    "Files another application sent",
    max_bytes=20 * 1024 * 1024,
    per_hour=200,
    keeping_time=True,
)
#: Added by staff on a record's page.
STAFF_FILES = outsider_use(
    "files.record",
    "Files staff add to records",
    max_bytes=_MOST,
    per_record=50,
    per_hour=200,
    keeping_time=True,
)
#: A report's figures, put on a record by the program as a person asked
#: ("Keep this"): no upload takes this kind.
KEPT_FILES = outsider_use(
    "files.kept_report",
    "Reports kept on records",
    extensions=(".csv", ".txt", ".xlsx"),
    choosable=(".csv", ".txt", ".xlsx"),
    max_bytes=_MOST,
    per_record=200,
    per_hour=200,
    # the program wrote it, with formulas already made text; a figure such as
    # "-1,200.00" must not be refused
    csv_refuse_formulas=False,
    keeping_time=True,
)


def keep(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    content: bytes,
    name: str,
    theirs: Callable[[bool], None],
) -> UUID:
    return add(ctx, record_type, record_id, (content,), theirs, KEPT_FILES, name)


def add(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    chunks: Iterable[bytes],
    theirs: Callable[[bool], None],
    kind: OutsiderUse = OWN_FILES,
    name: str = "",
) -> UUID:
    scope = TenantScope(ctx.tenant_id)
    try:
        return receive(
            ctx.db,
            provider=upload_provider(ctx.db, scope=scope),
            scope=scope,
            kind=kind,
            record_type=record_type,
            record_id=record_id,
            sender_id=UUID(ctx.actor_id),
            chunks=chunks,
            theirs=theirs,
            now=ctx.now,
            name=name,
        )
    except UnsafeFile as refused:
        raise ConflictError(str(refused), code="file_refused") from None
    except (StorageError, StorageNotInstalled):
        raise ConflictError("The file could not be stored.", code="storage") from None


def discard(ctx: ListContext, file_id: UUID) -> Callable[[], None]:
    """A file added in a request that is going to be rolled back: the row goes
    with the rollback, and what this answers takes the bytes."""
    found = ctx.db.get(TenantStoredFile, file_id)
    if found is None or found.tenant_id != ctx.tenant_id:
        return lambda: None
    provider, key = installed_provider(found.provider_code), found.storage_key
    return partial(_delete_left, provider, key)


def _delete_left(provider: StorageProvider, key: str) -> None:
    """A store that does not answer while cleaning up must not turn a plain
    refusal into an error page; the sweep for left bytes takes them."""
    try:
        provider.delete(key)
    except StorageError:
        _LOG.warning("bytes of a file that was not kept are left in the store")


def removable(ctx: ListContext, record_type: str, record_id: UUID) -> frozenset[UUID]:
    """The files this person added to this record with `add`."""
    found = ctx.db.query(TenantFileLink.file_id).join(
        TenantStoredFile, TenantStoredFile.id == TenantFileLink.file_id
    )
    return frozenset(
        row.file_id
        for row in found.filter(
            TenantFileLink.tenant_id == ctx.tenant_id,
            TenantFileLink.record_type == record_type,
            TenantFileLink.record_id == record_id,
            TenantFileLink.released_at.is_(None),
            TenantFileLink.linked_by == UUID(ctx.actor_id),
            TenantStoredFile.use_code == OWN_FILES.use.code,
        )
    )


def remove(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    theirs: Callable[[bool], None],
) -> None:
    theirs(True)
    if file_id not in removable(ctx, record_type, record_id):
        raise ConflictError("There is no such file here.", code="file_refused")
    release_file_link(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        file_id=file_id,
        record_type=record_type,
        record_id=record_id,
        now=ctx.now,
    )


def release_all(ctx: ListContext, record_type: str, record_id: UUID) -> list[UUID]:
    """The record is going: every file it holds is taken off, whoever added it."""
    found = ctx.db.query(TenantFileLink.file_id).filter(
        TenantFileLink.tenant_id == ctx.tenant_id,
        TenantFileLink.record_type == record_type,
        TenantFileLink.record_id == record_id,
        TenantFileLink.released_at.is_(None),
    )
    files = sorted(row.file_id for row in found)
    for file_id in files:
        release_file_link(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            file_id=file_id,
            record_type=record_type,
            record_id=record_id,
            now=ctx.now,
        )
    return files


def added_by_staff(
    db: Session, tenant_id: UUID, record_type: str, record_id: UUID
) -> list[UUID]:
    """The files staff added on the record's page, oldest first."""
    found = (
        db.query(TenantFileLink.file_id)
        .join(TenantStoredFile, TenantStoredFile.id == TenantFileLink.file_id)
        .filter(
            TenantFileLink.tenant_id == tenant_id,
            TenantFileLink.record_type == record_type,
            TenantFileLink.record_id == record_id,
            TenantFileLink.released_at.is_(None),
            TenantStoredFile.use_code == STAFF_FILES.use.code,
        )
        .order_by(TenantFileLink.linked_at)
    )
    return [row[0] for row in found.all()]


def staff_links(
    ctx: ListContext, record_type: str, record_id: UUID
) -> list[tuple[UUID, datetime, bool]]:
    """The files added on a page, oldest first: by staff, or by the record's
    own people (``False``), which staff see and don't take away."""
    found = ctx.db.query(
        TenantFileLink.file_id, TenantFileLink.linked_at, TenantStoredFile.use_code
    ).join(TenantStoredFile, TenantStoredFile.id == TenantFileLink.file_id)
    rows = found.filter(
        TenantFileLink.tenant_id == ctx.tenant_id,
        TenantFileLink.record_type == record_type,
        TenantFileLink.record_id == record_id,
        TenantFileLink.released_at.is_(None),
        TenantStoredFile.use_code.in_(
            (
                STAFF_FILES.use.code,
                OWN_FILES.use.code,
                KEPT_FILES.use.code,
                RECEIVED_FILES.use.code,
            )
        ),
    ).order_by(TenantFileLink.linked_at, TenantFileLink.file_id)
    return [
        (
            row.file_id,
            row.linked_at,
            row.use_code not in (OWN_FILES.use.code, RECEIVED_FILES.use.code),
        )
        for row in rows
    ]


def staff_add(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    chunks: Iterable[bytes],
    theirs: Callable[[bool], None],
) -> UUID:
    return add(ctx, record_type, record_id, chunks, theirs, STAFF_FILES)


def staff_remove(
    ctx: ListContext,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    theirs: Callable[[bool], None],
) -> None:
    """Only what was added on the page: a module's own files are not touched."""
    theirs(True)
    staffs = {i for i, _, staff in staff_links(ctx, record_type, record_id) if staff}
    if file_id not in staffs:
        raise ConflictError("There is no such file here.", code="file_refused")
    release_file_link(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        file_id=file_id,
        record_type=record_type,
        record_id=record_id,
        now=ctx.now,
    )


# -- a file added on a page, then sent with an answer --------------------------


def staff_waiting(
    ctx: ListContext, record_type: str, record_id: UUID
) -> list[tuple[UUID, str]]:
    """The files staff added to this record that nothing has taken yet."""
    staffs = {i for i, _, staff in staff_links(ctx, record_type, record_id) if staff}
    return [
        (link.file_id, link.original_filename)
        for link in list_file_links(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            record_type=record_type,
            record_id=record_id,
        )
        if link.file_id in staffs
    ]


def move(
    db: Session,
    tenant_id: UUID,
    file_id: UUID,
    source: tuple[str, UUID],
    target: tuple[str, UUID],
) -> None:
    """Hand a file a person added, or another application sent, from one record
    to another of the same module:
    a proof to the payment it belongs to. Who added it and when stay with it,
    and so does what the check of its content found; it no longer counts
    against the first record's files."""
    if "." not in source[0] or source[0].split(".")[0] != target[0].split(".")[0]:
        raise ConflictError("A file stays with its module.", code="file_refused")
    scope = TenantScope(tenant_id)
    held = db.execute(
        select(TenantFileLink)
        .join(TenantStoredFile, TenantStoredFile.id == TenantFileLink.file_id)
        .where(
            TenantFileLink.tenant_id == tenant_id,
            TenantFileLink.file_id == file_id,
            TenantFileLink.record_type == source[0],
            TenantFileLink.record_id == source[1],
            TenantFileLink.released_at.is_(None),
            TenantStoredFile.use_code.in_(
                (OWN_FILES.use.code, RECEIVED_FILES.use.code)
            ),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if held is None:
        raise ConflictError("There is no such file here.", code="file_refused")
    added, by, name = held.linked_at, held.linked_by, held.name
    release_file_link(
        db, scope=scope, file_id=file_id, record_type=source[0], record_id=source[1]
    )
    attach_file(
        db,
        scope=scope,
        file_id=file_id,
        record_type=target[0],
        record_id=target[1],
        now=added,
        linked_by=by,
        name=name,
    )


def move_staff_file(
    db: Session,
    *,
    scope: TenantScope,
    file_id: UUID,
    source: tuple[str, UUID],
    target: tuple[str, UUID],
    now: datetime,
) -> None:
    """Hang a waiting file on what carries it (``(record type, id)`` each). The
    caller has checked that it is waiting on ``source``."""
    release_file_link(
        db, scope=scope, file_id=file_id, record_type=source[0], record_id=source[1]
    )
    attach_file(
        db,
        scope=scope,
        file_id=file_id,
        record_type=target[0],
        record_id=target[1],
        now=now,
    )


def read_sent(
    db: Session,
    *,
    provider: StorageProvider,
    scope: TenantScope,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    theirs: Callable[[bool], None],
) -> VerifiedFile:
    """A staff file sent to somebody, read for them. ``theirs`` raises unless
    what carries it is still theirs to see; nothing staff did not send is read."""
    theirs(False)
    if get_file(db, scope=scope, file_id=file_id).use_code != STAFF_FILES.use.code or (
        (record_type, record_id)
        not in {
            (link.record_type, link.record_id)
            for link in active_links(db, scope=scope, file_id=file_id)
        }
    ):
        raise UnsafeFile("there is no such file here")
    return read_verified(
        provider,
        scope=scope,
        target=verified_read_target(db, scope=scope, file_ref=file_id),
        limit=STAFF_FILES.use.max_bytes_ceiling,
        allowed_media_types=media_types(STAFF_FILES.use.permitted),
    )


#: ``check(db, tenant_id, record_id, dispatch_id)``: whether that message may
#: carry the files of that record now, to whom it goes. Said by the module that
#: keeps the record; a record type nobody said carries nothing.
MaySend = Callable[[Session, UUID, UUID, UUID], bool]
_SENDABLE: dict[str, MaySend] = {}


def allow_sending(record_type: str, check: MaySend) -> None:
    _SENDABLE[record_type] = check


def attachment_ref(record_type: str, record_id: UUID, file_id: UUID) -> str:
    """What a message keeps of a file it carries: whose record it is, too."""
    return f"{record_type}:{record_id}:{file_id}"


def sent_attachment(context: AttachmentContext) -> bytes:
    """The relay's resolver for ``ATTACHED`` references: a staff file that
    still hangs on the record named, where that record's module says this very
    message may carry it. A file's number alone is refused."""
    scope = TenantScope(context.tenant_id)
    try:
        record_type, record, number = context.ref.ref.split(":")
        record_id, file_id = UUID(record), UUID(number)
    except ValueError:
        raise UnsafeFile("there is no such file here") from None
    check = _SENDABLE.get(record_type)
    if (
        check is None
        or (record_type, record_id)
        not in {
            (link.record_type, link.record_id)
            for link in active_links(context.db, scope=scope, file_id=file_id)
        }
        or get_file(context.db, scope=scope, file_id=file_id).use_code
        != STAFF_FILES.use.code
        or not check(context.db, context.tenant_id, record_id, context.dispatch_id)
    ):
        raise UnsafeFile("there is no such file here")
    target = verified_read_target(context.db, scope=scope, file_ref=file_id)
    return read_verified(
        upload_provider(context.db, scope=scope),
        scope=scope,
        target=target,
        limit=STAFF_FILES.use.max_bytes_ceiling,
        allowed_media_types=media_types(STAFF_FILES.use.permitted),
    ).content
