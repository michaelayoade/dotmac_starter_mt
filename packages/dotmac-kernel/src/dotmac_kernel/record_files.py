"""The files of one record that someone besides staff may take.

The module that stores files installs how to list and hand them over; a portal
asks here and names no module. Nothing installed: there are none."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from fastapi.responses import Response
from sqlalchemy.orm import Session

from dotmac_kernel.lists import ListContext


@dataclass(frozen=True)
class RecordFilesRoad:
    """``record_type`` is always the kind's full name, ``Resource.code``
    (``module.kind``), as a module's ``RecordFiles`` names it."""

    #: ``named(ctx, record_type, record_id)``: ``(file id, name)`` of the files
    #: this person may take, for an own record only.
    named: Callable[[ListContext, str, UUID], Sequence[tuple[UUID, str]]]
    #: ``hand_over(ctx, record_type, record_id, file_id)``: the download.
    #: Anything not allowed is answered "not found".
    hand_over: Callable[[ListContext, str, UUID, UUID], Response]
    #: ``add(ctx, record_type, record_id, chunks, theirs)``: one file of the
    #: person on their own record. ``theirs(lock)`` raises unless the record is
    #: theirs and takes files; it is asked again under the lock. It answers the
    #: stored file's id. Refusals are ``ConflictError`` in words.
    add: Callable[..., UUID] | None = None
    #: ``discard(ctx, file_id)``: before an `add` of this request is rolled
    #: back, what to call afterwards so that the stored bytes go too.
    discard: Callable[[ListContext, UUID], Callable[[], None]] | None = None
    #: ``move(db, tenant_id, file_id, source, target)``: hand a file a person
    #: added to the record it belongs to (``(record type, id)`` each, full
    #: names, both of one module), keeping who and when; it no longer counts
    #: against the first. Refused unless it hangs on ``source``. Only the module
    #: that owns both records asks it.
    move: Callable[..., None] | None = None
    #: ``remove(ctx, record_type, record_id, file_id, theirs)``: one they added.
    remove: Callable[..., None] | None = None
    #: ``removable(ctx, record_type, record_id)``: the file ids they added.
    removable: Callable[[ListContext, str, UUID], frozenset[UUID]] | None = None
    #: ``release_all(ctx, record_type, record_id)``: a line is going; every file
    #: on it is taken off. Answers their ids.
    release_all: Callable[[ListContext, str, UUID], Sequence[UUID]] | None = None
    #: The files added on a record's pages: ``(file id, label, staff's own)``.
    staff_named: (
        Callable[[ListContext, str, UUID], Sequence[tuple[UUID, str, bool]]] | None
    ) = None
    #: ``not_here(ctx, record_type, record_id)``: what to say at each file of
    #: the record that can't be had from the storage, for who may see the file.
    not_here: Callable[[ListContext, str, UUID], Mapping[UUID, str]] | None = None
    #: As ``add``, ``remove`` and ``hand_over``, for staff on any record.
    staff_add: Callable[..., UUID] | None = None
    #: ``keep(ctx, record_type, record_id, content, name, theirs)``: a file the
    #: program made (a report's figures) as a person asked.
    keep: Callable[..., UUID] | None = None
    staff_remove: Callable[..., None] | None = None
    #: ``count(db, tenant_id, record_type, record_id)``: how many files the
    #: record has, whoever added them. No content is read and nothing is shown.
    count: Callable[..., int] | None = None
    #: ``marks(ctx, record_type, record_id)``: who besides staff each file added
    #: on the record's pages is shown to.
    marks: Callable[[ListContext, str, UUID], Mapping[UUID, frozenset[str]]] | None = (
        None
    )
    #: ``mark(ctx, record_type, record_id, file_id, audiences)``: say that for
    #: one such file. The caller has asked who may; none closes it again.
    mark: Callable[[ListContext, str, UUID, UUID, frozenset[str]], None] | None = None
    staff_take: Callable[[ListContext, str, UUID, UUID], Response] | None = None
    #: ``checked_name(db, tenant_id, record_type, record_id, file_id)`` and
    #: ``checked_read`` with the same words: a file the record's own people
    #: added, for a module that has itself checked that this person may take it
    #: (a slip waiting for them). The first answers its name ("" for none), the
    #: second ``(name, content type, bytes)`` or ``None``. Nothing is written.
    checked_name: Callable[[Session, UUID, str, UUID, UUID], str] | None = None
    checked_read: (
        Callable[[Session, UUID, str, UUID, UUID], tuple[str, str, bytes] | None] | None
    ) = None
    #: ``sendable(db, tenant_id, record_type, record_id)``: ``(file id, name,
    #: size, sha256)`` of the files a list that declares files may send to
    #: another application, and ``sent_read`` the bytes of one of them. The
    #: list's own scope and row filter are what allows it.
    sendable: (
        Callable[[Session, UUID, str, UUID], Sequence[tuple[UUID, str, int, str]]]
        | None
    ) = None
    sent_read: Callable[[Session, UUID, str, UUID, UUID], bytes | None] | None = None
    #: For a record the asking module has itself said anyone may read: no
    #: sign-in, so nothing is checked here but that staff added the file to it.
    #: ``open_named(db, tenant_id, record_type, record_id)``: ``(file id, name)``.
    open_named: (
        Callable[[Session, UUID, str, UUID], Sequence[tuple[UUID, str]]] | None
    ) = None
    #: ``open_take(db, tenant_id, record_type, record_id, file_id)``.
    open_take: Callable[[Session, UUID, str, UUID, UUID], Response] | None = None


_ROAD: list[RecordFilesRoad] = []


def install_record_files(road: RecordFilesRoad) -> None:
    _ROAD[:] = [road]


def record_files_road() -> RecordFilesRoad | None:
    return _ROAD[0] if _ROAD else None


#: ``(db, tenant_id, record_type, record_ids, audience, actor_id)``: take the
#: audience's mark off what these records hold. One per module that keeps marks.
Closer = Callable[[Session, UUID, str, Sequence[UUID], str, str], None]
_CLOSERS: dict[str, Closer] = {}


def closes_marks(module: str, closer: Closer) -> None:
    _CLOSERS[module] = closer


def withdraw_marks(
    db: Session,
    tenant_id: UUID,
    record_type: str,
    record_ids: Sequence[UUID],
    audience: str,
    actor_id: str,
) -> None:
    """What was marked for ``audience`` on these records is staff's again."""
    for closer in _CLOSERS.values():
        closer(db, tenant_id, record_type, record_ids, audience, actor_id)


__all__ = [
    "RecordFilesRoad",
    "closes_marks",
    "install_record_files",
    "record_files_road",
    "withdraw_marks",
]
