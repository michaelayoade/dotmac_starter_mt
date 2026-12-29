"""What a requester sees of their own tickets.

A customer, a reseller or an employee (any actor of a requester kind) sees only
the tickets that name them, and only a fixed list of fields. Staff-only fields
are never in the result types, so they cannot leak by a later edit of a query:
the assignee, the team, tags, the contact block, who opened it, the category's
internal settings, internal notes, removed comments and the hidden description.

Every function runs in the CALLER's save (reads only, nothing is written or
locked) and takes ``scope`` as a keyword. The application states who the
requester is (``RequesterScope``); this module never decides that from a value
the requester typed. A ticket that is not theirs is "not found", never
"forbidden", so its existence is not revealed.

Who owns a ticket: the requester's PARTY ID, and nothing else by default. An
address is too loose (households, resellers and staff share addresses), so a
ticket is matched by address only when it names no party at all AND the
application states, in the scope's ``verified_emails``, that this address is
verified for this requester. A ticket that names another party is never shown
because its address matches.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from sqlalchemy import ColumnElement, and_, false, func, or_, select
from sqlalchemy.orm import Session

from dotmac_ticketing import conversation
from dotmac_ticketing.contracts import REQUESTER_KINDS, FileRef, RequesterScope
from dotmac_ticketing.models import TenantTicket, TenantTicketComment, TicketCategory
from dotmac_ticketing.ports import TicketingPorts, due_dates, ticketing_ports

#: A safety bound on one page, not a business rule.
MAX_PER_PAGE = 100


@dataclass(frozen=True, slots=True)
class CustomerTicketRow:
    id: UUID
    number: str
    title: str
    status: str
    priority: str
    channel: str | None
    category_code: str | None
    due_at: datetime | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    closed_at: datetime | None


@dataclass(frozen=True, slots=True)
class CustomerTicketPage:
    rows: tuple[CustomerTicketRow, ...]
    total: int  #: the rows the filter selects, whatever the page
    page: int
    per_page: int


@dataclass(frozen=True, slots=True)
class CustomerComment:
    id: UUID
    body: str
    created_at: datetime
    edited_at: datetime | None
    author_kind: str | None  #: a kind only, never a staff member's id
    mine: bool


@dataclass(frozen=True, slots=True)
class CustomerTicketView:
    ticket: CustomerTicketRow
    description: str | None  #: None when the description is hidden from requesters
    description_hidden: bool
    comments: tuple[CustomerComment, ...]
    files: dict[UUID | None, tuple[FileRef, ...]]  #: by comment; None is the ticket's


def _owned_by(requester: RequesterScope) -> ColumnElement[bool]:
    """The database form of ``RequesterScope.owns``: the party id decides, and a
    verified address counts only for a ticket with no party at all."""
    if requester.actor.kind not in REQUESTER_KINDS:
        return false()
    clauses: list[ColumnElement[bool]] = []
    if requester.parties:
        clauses.append(TenantTicket.requested_by_id.in_(sorted(requester.parties)))
    addresses = sorted(
        {a.strip().casefold() for a in requester.verified_emails if a and a.strip()}
    )
    if addresses:
        clauses.append(
            and_(
                TenantTicket.requested_by_id.is_(None),
                func.lower(func.btrim(TenantTicket.requester_email)).in_(addresses),
            )
        )
    return or_(*clauses) if clauses else false()


def _row(
    t: TenantTicket, category_code: str | None, due_at: datetime | None
) -> CustomerTicketRow:
    return CustomerTicketRow(
        id=t.id,
        number=t.number,
        title=t.title,
        status=t.status,
        priority=t.priority,
        channel=t.channel,
        category_code=category_code,
        due_at=due_at,
        created_at=t.created_at,
        updated_at=t.updated_at,
        resolved_at=t.resolved_at,
        closed_at=t.closed_at,
    )


def customer_tickets(
    db: Session,
    *,
    scope: TenantScope,
    requester: RequesterScope,
    page: int = 1,
    per_page: int = 25,
) -> CustomerTicketPage:
    """The requester's own tickets, newest first. The filter is applied before
    the page is cut and before the total is counted, so the total is the
    number of rows the requester could page through."""
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    if page < 1 or per_page < 1:
        raise BadRequestError("page and per_page must be positive")
    per_page = min(per_page, MAX_PER_PAGE)
    where = (
        TenantTicket.tenant_id == scope.tenant_id,
        _owned_by(requester),
    )
    total = int(
        db.scalar(select(func.count()).select_from(TenantTicket).where(*where)) or 0
    )
    rows = db.execute(
        select(TenantTicket, TicketCategory.code)
        .outerjoin(
            TicketCategory,
            and_(
                TicketCategory.tenant_id == TenantTicket.tenant_id,
                TicketCategory.id == TenantTicket.category_id,
            ),
        )
        .where(*where)
        .order_by(TenantTicket.created_at.desc(), TenantTicket.id.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
    ).all()
    due = due_dates(db, scope, [t.id for t, _ in rows])
    return CustomerTicketPage(
        tuple(_row(t, code, due.get(t.id)) for t, code in rows), total, page, per_page
    )


def customer_ticket(
    db: Session,
    *,
    scope: TenantScope,
    requester: RequesterScope,
    ticket_id: UUID,
    ports: TicketingPorts | None = None,
) -> CustomerTicketView:
    """One of the requester's own tickets: public comments only (internal and
    removed ones never), the description only when it is not hidden, and the
    files that follow those comments' visibility."""
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    found = db.execute(
        select(TenantTicket, TicketCategory.code)
        .outerjoin(
            TicketCategory,
            and_(
                TicketCategory.tenant_id == TenantTicket.tenant_id,
                TicketCategory.id == TenantTicket.category_id,
            ),
        )
        .where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.id == ticket_id,
            _owned_by(requester),
        )
    ).first()
    if found is None:
        raise NotFoundError("ticket was not found")
    ticket, category_code = found
    comments = db.scalars(
        select(TenantTicketComment)
        .where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.ticket_id == ticket.id,
            TenantTicketComment.is_internal.is_(False),
            TenantTicketComment.deleted_at.is_(None),
        )
        .order_by(TenantTicketComment.created_at.asc(), TenantTicketComment.id.asc())
    ).all()
    shown = tuple(
        CustomerComment(
            id=c.id,
            body=c.body,
            created_at=c.created_at,
            edited_at=c.edited_at,
            author_kind=c.author_kind,
            mine=(
                c.author_kind in REQUESTER_KINDS
                and c.author_id is not None
                and c.author_id in requester.parties
            ),
        )
        for c in comments
    )
    return CustomerTicketView(
        ticket=_row(
            ticket, category_code, due_dates(db, scope, [ticket.id]).get(ticket.id)
        ),
        description_hidden=bool(ticket.description_internal),
        description=None if ticket.description_internal else ticket.description,
        comments=shown,
        files=_files(db, scope, ticket.id, ports),
    )


def _files(
    db: Session, scope: TenantScope, ticket_id: UUID, ports: TicketingPorts | None
) -> dict[UUID | None, tuple[FileRef, ...]]:
    ports = ports or ticketing_ports()
    if ports.files is None:
        return {}
    return conversation.files_of(
        db, scope=scope, ticket_id=ticket_id, viewer="requester", ports=ports
    )


__all__ = [
    "MAX_PER_PAGE",
    "CustomerComment",
    "CustomerTicketPage",
    "CustomerTicketRow",
    "CustomerTicketView",
    "customer_ticket",
    "customer_tickets",
]
