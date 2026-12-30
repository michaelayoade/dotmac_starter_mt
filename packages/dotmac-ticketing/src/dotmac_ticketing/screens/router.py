"""JSON API for the field app. Bearer auth; every route names a declared
`ticketing.*` permission. Internal notes reach only a caller that asks for them
AND holds `ticketing.work`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import (
    authorize_party,
    get_db,
    require_permission,
    require_tenant,
)
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_ui.previews import PreviewViewer
from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from dotmac_ticketing import (
    Priority,
    Status,
    TicketActor,
    TicketFilter,
)
from dotmac_ticketing import (
    comments_for as core_comments_for,
)
from dotmac_ticketing import (
    get_ticket as core_get_ticket,
)
from dotmac_ticketing import (
    names_by_kind as core_names_by_kind,
)
from dotmac_ticketing import (
    next_statuses as core_next_statuses,
)
from dotmac_ticketing import (
    page_of_tickets as core_page_of_tickets,
)
from dotmac_ticketing import (
    people_names as core_people_names,
)
from dotmac_ticketing import (
    reply as core_reply,
)
from dotmac_ticketing.ports import due_dates
from dotmac_ticketing.screens import views
from dotmac_ticketing.screens.commands import move_road
from dotmac_ticketing.screens.ports import screen_ports


def holds_for(db: Session, tenant: Tenant, party: Party) -> Callable[[str], bool]:
    cache: dict[str, bool] = {}

    def holds(code: str) -> bool:
        if code not in cache:
            try:
                cache[code] = authorize_party(db, tenant=tenant, party=party, code=code)
            except UndeclaredPermissionError:
                cache[code] = False
        return cache[code]

    return holds


def _viewer(db: Session, tenant: Tenant, party: Party) -> PreviewViewer:
    return PreviewViewer(str(party.id), holds_for(db, tenant, party))


router = APIRouter(
    prefix="/api/v1/tickets",
    tags=["ticketing"],
    dependencies=[Depends(require_tenant)],
)

MAX_PER_PAGE = 100
ADMINISTER = "ticketing.administer"


class SubjectRead(BaseModel):
    kind: str
    id: str
    label: str


class TicketRead(BaseModel):
    id: UUID
    number: str
    title: str
    description: str | None
    status: str
    status_reason: str | None
    priority: str
    channel: str | None
    assigned_to_id: UUID | None
    assigned_to_name: str | None
    requested_by_id: UUID | None
    opened_by_id: UUID | None
    due_at: datetime | None
    resolved_at: datetime | None
    closed_at: datetime | None
    tags: list[str]
    version: int
    created_at: datetime
    updated_at: datetime
    customer: SubjectRead | None
    next_statuses: list[str]


class TicketPageRead(BaseModel):
    items: list[TicketRead]
    page: int
    per_page: int
    total: int
    pages: int


class CommentRead(BaseModel):
    id: UUID
    ticket_id: UUID
    body: str
    is_internal: bool
    author_id: UUID | None
    author_name: str | None
    author_kind: str | None
    created_at: datetime


class CommentListRead(BaseModel):
    items: list[CommentRead]


class CommentWrite(BaseModel):
    body: str = Field(min_length=1, max_length=20000)
    is_internal: bool = False


class CommentCreated(BaseModel):
    comment: CommentRead
    replayed: bool


class TransitionWrite(BaseModel):
    status: str
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=64)


def _ticket(
    db: Session,
    scope: TenantScope,
    items: list[Any],
    viewer: PreviewViewer,
) -> list[TicketRead]:
    names = core_people_names(db, scope, [t.assigned_to_id for t in items])
    subjects = views.subject_refs(db, scope, [t.id for t in items], viewer)
    due = due_dates(db, scope, [t.id for t in items])
    out: list[TicketRead] = []
    for t in items:
        ref = subjects.get(t.id)
        out.append(
            TicketRead(
                id=t.id,
                number=t.number,
                title=t.title,
                description=t.description,
                status=t.status,
                status_reason=t.status_reason,
                priority=t.priority,
                channel=t.channel,
                assigned_to_id=t.assigned_to_id,
                assigned_to_name=names.get(t.assigned_to_id)
                if t.assigned_to_id
                else None,
                requested_by_id=t.requested_by_id,
                opened_by_id=t.opened_by_id,
                due_at=due.get(t.id),
                resolved_at=t.resolved_at,
                closed_at=t.closed_at,
                tags=list(t.tags or []),
                version=t.version,
                created_at=t.created_at,
                updated_at=t.updated_at,
                customer=SubjectRead(kind=ref.kind, id=ref.id, label=ref.label)
                if ref
                else None,
                next_statuses=[s.value for s in core_next_statuses(t.status)],
            )
        )
    return out


def _comments(db: Session, scope: TenantScope, items: list[Any]) -> list[CommentRead]:
    names = core_names_by_kind(db, scope, [(c.author_id, c.author_kind) for c in items])
    return [
        CommentRead(
            id=c.id,
            ticket_id=c.ticket_id,
            body=c.body,
            is_internal=c.is_internal,
            author_id=c.author_id,
            author_name=names.get(c.author_id) if c.author_id else None,
            author_kind=c.author_kind,
            created_at=c.created_at,
        )
        for c in items
    ]


def _enum(enum: type, raw: str, label: str) -> Any:
    try:
        return enum(raw)
    except ValueError as exc:
        raise BadRequestError(f"unknown {label}") from exc


@router.get("", response_model=TicketPageRead)
def list_tickets(
    assigned: str | None = Query(default=None, pattern="^(me|none)$"),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=25, ge=1, le=MAX_PER_PAGE),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_permission("ticketing.read")),
) -> TicketPageRead:
    scope = TenantScope(tenant.id)
    statuses = open_only = None
    if status_filter == "open_any":
        open_only = True
    elif status_filter:
        statuses = frozenset({_enum(Status, status_filter, "status")})
    flt = TicketFilter(
        statuses=statuses,
        open_only=bool(open_only),
        assigned_to_id=party.id if assigned == "me" else None,
        unassigned=assigned == "none",
    )
    result = core_page_of_tickets(
        db,
        scope=scope,
        filters=flt,
        sort="updated_at",
        descending=True,
        limit=per_page,
        offset=(page - 1) * per_page,
    )
    return TicketPageRead(
        items=_ticket(db, scope, result.items, _viewer(db, tenant, party)),
        page=page,
        per_page=per_page,
        total=result.total,
        pages=max(1, -(-result.total // per_page)),
    )


@router.get("/{ticket_id}", response_model=TicketRead)
def get_ticket(
    ticket_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_permission("ticketing.read")),
) -> TicketRead:
    scope = TenantScope(tenant.id)
    ticket = core_get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert ticket is not None
    return _ticket(db, scope, [ticket], _viewer(db, tenant, party))[0]


@router.get("/{ticket_id}/comments", response_model=CommentListRead)
def list_comments(
    ticket_id: UUID,
    include_internal: bool = Query(default=False),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_permission("ticketing.read")),
) -> CommentListRead:
    scope = TenantScope(tenant.id)
    core_get_ticket(db, scope=scope, ticket_id=ticket_id)
    if include_internal and not holds_for(db, tenant, party)("ticketing.work"):
        raise ForbiddenError("internal notes need the work permission")
    rows = core_comments_for(db, scope, ticket_id, include_internal)
    return CommentListRead(items=_comments(db, scope, rows))


@router.post("/{ticket_id}/comments", response_model=CommentCreated)
def add_comment(
    ticket_id: UUID,
    payload: CommentWrite,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", max_length=120),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_permission("ticketing.work")),
) -> CommentCreated:
    scope = TenantScope(tenant.id)
    result = core_reply(
        db,
        proof=None,
        scope=scope,
        actor=TicketActor.staff(party.id),
        holds=holds_for(db, tenant, party),
        ticket_id=ticket_id,
        body=payload.body,
        is_internal=payload.is_internal,
        key=idempotency_key,
    )
    response.status_code = status.HTTP_200_OK if result.replayed else 201
    return CommentCreated(
        comment=_comments(db, scope, [result.comment])[0], replayed=result.replayed
    )


@router.post("/{ticket_id}/transition", response_model=TicketRead)
def transition(
    ticket_id: UUID,
    payload: TransitionWrite,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_permission("ticketing.work")),
) -> TicketRead:
    scope = TenantScope(tenant.id)
    target = _enum(Status, payload.status, "status")
    holds = holds_for(db, tenant, party)
    # The same road as the page and the list: the definition's action.
    move_road(
        db,
        scope=scope,
        actor=TicketActor.staff(party.id),
        holds=holds,
        ticket_id=ticket_id,
        expected_version=payload.expected_version,
        target=target,
        reason=payload.reason,
    )
    ticket = core_get_ticket(db, scope=scope, ticket_id=ticket_id)
    assert ticket is not None
    return _ticket(db, scope, [ticket], _viewer(db, tenant, party))[0]


_ = (Priority, screen_ports)
