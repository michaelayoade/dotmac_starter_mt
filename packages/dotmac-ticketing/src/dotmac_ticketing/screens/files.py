"""Ticket attachments kept by ``dotmac-files``: the Starter ``FilesPort``.

``dotmac-files`` holds the bytes and which record uses each file. Who may see a
file is the ticketing core's rule, so visibility is not stored here.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from dotmac_files import (
    FileAlreadyLinked,
    RecordFiles,
    active_link,
    attach_file,
    list_file_links,
    outsider_use,
    release_file_link,
    request_deletion_if_unreferenced,
    require_uploader,
)
from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_ticketing import (
    COMMENT_KIND,
    TICKET_KIND,
    FileRef,
    FileVisibility,
    TicketActor,
    comment_ticket_id,
)
from dotmac_ticketing.service import get_ticket, list_comments


def _record_type(kind: str) -> str:
    return f"ticketing.{kind}"


#: Where a customer's files hang, and what they may send.
COMMENT_RECORD = _record_type(COMMENT_KIND)
#: Where files added on the ticket's page hang, until an answer takes one. Only
#: staff see them there.
PAGE_RECORD = _record_type(TICKET_KIND)


TICKET_REPLY_FILES = outsider_use(
    "ticketing.reply",
    "Files in a customer's answer",
    extensions=(".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf"),
)


class StoredTicketFiles:
    def attach(
        self,
        db: Session,
        scope: TenantScope,
        kind: str,
        record_id: UUID,
        file_refs: Sequence[FileRef],
        visibility: FileVisibility,
        actor: TicketActor,
        ticket_id: UUID,
    ) -> None:
        """A file already on this ticket is moved; any other must be free and
        uploaded by the person attaching it."""
        for ref in file_refs:
            link = active_link(db, scope=scope, file_id=ref.file_id)
            if link is None:
                if actor.party_id is None:
                    raise FileAlreadyLinked("only its uploader may attach a file")
                require_uploader(
                    db, scope=scope, file_id=ref.file_id, person_id=actor.party_id
                )
            elif not (
                link.record_type == _record_type(kind) and link.record_id == record_id
            ):
                if not self._on_ticket(
                    db, scope, link.record_type, link.record_id, ticket_id
                ):
                    raise FileAlreadyLinked("that file belongs to another record")
                release_file_link(
                    db,
                    scope=scope,
                    file_id=ref.file_id,
                    record_type=link.record_type,
                    record_id=link.record_id,
                )
            attach_file(
                db,
                scope=scope,
                file_id=ref.file_id,
                record_type=_record_type(kind),
                record_id=record_id,
                now=datetime.now(UTC),
            )

    def _on_ticket(
        self,
        db: Session,
        scope: TenantScope,
        record_type: str,
        record_id: UUID,
        ticket_id: UUID,
    ) -> bool:
        if record_type == _record_type(TICKET_KIND):
            return record_id == ticket_id
        if record_type != _record_type(COMMENT_KIND):
            return False
        return comment_ticket_id(db, scope=scope, comment_id=record_id) == ticket_id

    def list(
        self, db: Session, scope: TenantScope, kind: str, ids: Sequence[UUID]
    ) -> dict[UUID, tuple[FileRef, ...]]:
        found = {}
        for record_id in ids:
            links = list_file_links(
                db, scope=scope, record_type=_record_type(kind), record_id=record_id
            )
            if links:
                found[record_id] = tuple(FileRef(link.file_id) for link in links)
        return found

    def move(
        self, db: Session, scope: TenantScope, from_ticket: UUID, to_ticket: UUID
    ) -> None:
        """Comment files follow their comments; only the ticket's own move."""
        record_type = _record_type(TICKET_KIND)
        for link in list_file_links(
            db, scope=scope, record_type=record_type, record_id=from_ticket
        ):
            release_file_link(
                db,
                scope=scope,
                file_id=link.file_id,
                record_type=record_type,
                record_id=from_ticket,
            )
            attach_file(
                db,
                scope=scope,
                file_id=link.file_id,
                record_type=record_type,
                record_id=to_ticket,
                now=datetime.now(UTC),
            )

    def remove(
        self, db: Session, scope: TenantScope, records: Sequence[tuple[str, UUID]]
    ) -> None:
        for kind, record_id in records:
            record_type = _record_type(kind)
            for link in list_file_links(
                db, scope=scope, record_type=record_type, record_id=record_id
            ):
                release_file_link(
                    db,
                    scope=scope,
                    file_id=link.file_id,
                    record_type=record_type,
                    record_id=record_id,
                )
                # Kept where another module remembers the file by id.
                request_deletion_if_unreferenced(
                    db, scope=scope, file_id=link.file_id, now=datetime.now(UTC)
                )


def _may_see_ticket_file(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    ticket = get_ticket(db, scope=scope, ticket_id=record_id, required=False)
    return ticket is not None and holds("ticketing.read")


def _may_see_comment_file(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    ticket_id = comment_ticket_id(db, scope=scope, comment_id=record_id)
    if (
        ticket_id is None
        or get_ticket(db, scope=scope, ticket_id=ticket_id, required=False) is None
    ):
        return False
    for one in list_comments(
        db, scope=scope, ticket_id=ticket_id, include_internal=True
    ):
        if one.id == record_id:
            # an internal note's file asks the right to work on tickets
            return holds("ticketing.work" if one.is_internal else "ticketing.read")
    return False


#: Who may download a file of a ticket or of its conversation.
RECORD_FILES = (
    RecordFiles(_record_type(TICKET_KIND), _may_see_ticket_file),
    RecordFiles(_record_type(COMMENT_KIND), _may_see_comment_file),
)


__all__ = [
    "COMMENT_RECORD",
    "PAGE_RECORD",
    "RECORD_FILES",
    "TICKET_REPLY_FILES",
    "StoredTicketFiles",
]
