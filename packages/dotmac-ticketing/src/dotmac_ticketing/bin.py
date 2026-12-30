"""Tickets in the shared recycle bin.

Only the ticket row is marked. Its comments, people, links, relations,
mentions, confirmations and history follow it by row policy (``tk_0015``), so
deleting hides them, restoring brings them back and nothing can be added to a
deleted ticket. ``ticket_comments.deleted_at`` keeps its own meaning, a comment
a person removed, and the bin never touches it.

Permanent removal deletes the ticket and everything of its own (``tk_0016``
declares the tables); one audit line with its number stays.

Never commits: the caller's save also holds the bin entry and its audit line.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.recycle_bin import (
    ChildTable,
    DeletePreview,
    ExportRows,
    PersonQuery,
    PreviewLine,
    RecordHit,
    RecordTypeSpec,
    RemovalBlocked,
    mark_deleted,
    marked_rows,
    restore_marked,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_ticketing.conversation import COMMENT_KIND
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TenantTicketComment,
    TicketConfirmation,
    TicketLinkRow,
    TicketMention,
    TicketPerson,
    TicketRelation,
)
from dotmac_ticketing.ports import TICKET_KIND, BinObserver, ticketing_ports
from dotmac_ticketing.relations import MERGED_INTO

TICKET_RECORD_TYPE = "ticketing.ticket"

#: (model, column holding the ticket's id): what follows a ticket.
CHILDREN = (
    (TenantTicketComment, "ticket_id"),
    (TenantTicketChange, "ticket_id"),
    (TicketPerson, "ticket_id"),
    (TicketLinkRow, "ticket_id"),
    (TicketRelation, "ticket_id"),
    (TicketRelation, "other_id"),
    (TicketMention, "ticket_id"),
    (TicketConfirmation, "ticket_id"),
)

_EXPORTED = (
    ("comments", TenantTicketComment),
    ("history", TenantTicketChange),
    ("people", TicketPerson),
    ("links", TicketLinkRow),
    ("confirmations", TicketConfirmation),
)
#: Never exported.
_SECRET_COLUMNS = frozenset({"token_digest"})


def _row(item: Any) -> dict[str, object]:
    return {
        column.key: getattr(item, column.key)
        for column in item.__table__.columns
        if column.key not in _SECRET_COLUMNS
    }


def _children(
    db: Session, scope: TenantScope, model: Any, ticket_id: UUID
) -> Sequence[Any]:
    return db.scalars(
        select(model).where(
            model.tenant_id == scope.tenant_id, model.ticket_id == ticket_id
        )
    ).all()


def _file_records(
    db: Session, scope: TenantScope, ticket_id: UUID
) -> list[tuple[str, UUID]]:
    """What can carry a file: the ticket and each of its comments."""
    comments = db.scalars(
        select(TenantTicketComment.id).where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.ticket_id == ticket_id,
        )
    )
    return [(TICKET_KIND, ticket_id), *((COMMENT_KIND, c) for c in comments)]


def _merged_sources_remain(db: Session, scope: TenantScope, ticket_id: UUID) -> bool:
    """A ticket merged into this one that is live or can still be restored
    would be left pointing nowhere."""
    by_relation = select(TicketRelation.ticket_id).where(
        TicketRelation.tenant_id == scope.tenant_id,
        TicketRelation.other_id == ticket_id,
        TicketRelation.kind == MERGED_INTO,
    )
    found = db.scalar(
        select(TenantTicket.id)
        .where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.id != ticket_id,
            or_(
                TenantTicket.merged_into_id == ticket_id,
                TenantTicket.id.in_(by_relation),
            ),
            or_(
                TenantTicket.deleted_at.is_(None),
                TenantTicket.bin_entry_id.is_not(None),
            ),
        )
        .limit(1)
    )
    return found is not None


class TicketHandler:
    """`dotmac_kernel.recycle_bin.RecordHandler` for tickets."""

    def find(
        self, db: Session, scope: TenantScope, query: PersonQuery
    ) -> Sequence[RecordHit]:
        matches: list[tuple[str, Any]] = []
        if query.number:
            matches.append(("number", TenantTicket.number == query.number.strip()))
        if query.person_id:
            matches.append(("person", TenantTicket.requested_by_id == query.person_id))
        if query.email:
            email = query.email.strip().lower()
            matches.append(
                (
                    "email",
                    or_(
                        func.lower(TenantTicket.requester_email) == email,
                        func.lower(TenantTicket.contact_email) == email,
                    ),
                )
            )
        if query.phone:
            matches.append(("phone", TenantTicket.contact_phone == query.phone.strip()))
        if query.name:
            name = query.name.strip().lower()
            matches.append(("name", func.lower(TenantTicket.contact_name) == name))
        hits: dict[UUID, RecordHit] = {}
        for matched, condition in matches:
            for ticket in db.scalars(
                select(TenantTicket).where(
                    TenantTicket.tenant_id == scope.tenant_id,
                    TenantTicket.deleted_at.is_(None),
                    condition,
                )
            ):
                hits.setdefault(
                    ticket.id,
                    RecordHit(
                        ticket.id,
                        ticket.number,
                        person_id=ticket.requested_by_id,
                        matched=matched,
                    ),
                )
        return tuple(hits.values())

    def preview(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> DeletePreview:
        # A merge records a relation; an imported ticket may carry the column.
        by_column = db.scalar(
            select(func.count())
            .select_from(TenantTicket)
            .where(
                TenantTicket.tenant_id == scope.tenant_id,
                TenantTicket.merged_into_id == record_id,
                TenantTicket.deleted_at.is_(None),
            )
        )
        # A relation from a deleted ticket is not seen: its row follows it.
        by_relation = db.scalar(
            select(func.count())
            .select_from(TicketRelation)
            .where(
                TicketRelation.tenant_id == scope.tenant_id,
                TicketRelation.other_id == record_id,
                TicketRelation.kind == MERGED_INTO,
            )
        )
        merged = bool(by_column or by_relation)
        goes = [
            PreviewLine(label, len(_children(db, scope, model, record_id)))
            for label, model in (
                ("Comments", TenantTicketComment),
                ("Links", TicketLinkRow),
                ("Related tickets", TicketRelation),
            )
        ]
        goes.append(
            PreviewLine(
                "History lines",
                len(_children(db, scope, TenantTicketChange, record_id)),
            )
        )
        return DeletePreview(
            goes=tuple(goes),
            stays=(),
            refused="Other tickets were merged into this one." if merged else None,
        )

    def export(self, db: Session, scope: TenantScope, record_id: UUID) -> ExportRows:
        rows: dict[str, list[Mapping[str, object]]] = {
            "ticket": [
                _row(ticket)
                for ticket in db.scalars(
                    select(TenantTicket).where(
                        TenantTicket.tenant_id == scope.tenant_id,
                        TenantTicket.id == record_id,
                    )
                )
            ]
        }
        for name, model in _EXPORTED:
            rows[name] = [_row(i) for i in _children(db, scope, model, record_id)]
        return rows

    def delete(
        self,
        db: Session,
        scope: TenantScope,
        record_id: UUID,
        entry_id: UUID,
        now: datetime,
    ) -> None:
        mark_deleted(
            db,
            scope,
            TenantTicket,
            TenantTicket.id == record_id,
            entry_id=entry_id,
            now=now,
        )
        for observer in ticketing_ports().observers:
            if isinstance(observer, BinObserver):
                observer.binned(db, scope, record_id, now)

    def restore(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        restore_marked(db, scope, entry_id, TenantTicket)

    def parts(self, db: Session, scope: TenantScope, record_id: UUID) -> Sequence[UUID]:
        files = ticketing_ports().files
        if files is None:
            return ()
        found: list[UUID] = []
        records = _file_records(db, scope, record_id)
        for kind in (TICKET_KIND, COMMENT_KIND):
            ids = [record for owner, record in records if owner == kind]
            if ids:
                for refs in files.list(db, scope, kind, ids).values():
                    found.extend(ref.file_id for ref in refs)
        return found

    def remove(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        """What must happen before the rows are deleted."""
        for ticket in db.scalars(marked_rows(scope, TenantTicket, entry_id)).all():
            if _merged_sources_remain(db, scope, ticket.id):
                raise RemovalBlocked(
                    "A ticket merged into this one has not been removed yet."
                )
            files = ticketing_ports().files
            if files is not None:
                files.remove(db, scope, _file_records(db, scope, ticket.id))


TICKET = TicketHandler()


def removal_counts(
    db: Session, *, scope: TenantScope, ticket_id: UUID
) -> dict[str, int]:
    """What goes with a ticket, for the delete confirmation."""
    return {
        name: len(_children(db, scope, model, ticket_id))
        for name, model in (
            ("comments", TenantTicketComment),
            ("history", TenantTicketChange),
        )
    } | {"files": len(TICKET.parts(db, scope, ticket_id))}


def ticket_record_type() -> RecordTypeSpec:
    models = "dotmac_ticketing.models"
    return RecordTypeSpec(
        TICKET_RECORD_TYPE,
        "Ticket",
        "dotmac_ticketing.bin:TICKET",
        (f"{models}:TenantTicket",),
        children=tuple(
            ChildTable(f"{models}:{model.__name__}", column)
            for model, column in CHILDREN
        ),
    )


__all__ = [
    "removal_counts",
    "CHILDREN",
    "TICKET",
    "TICKET_RECORD_TYPE",
    "ticket_record_type",
]
