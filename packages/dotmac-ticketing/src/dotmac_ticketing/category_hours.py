"""A category's first-answer and solution hours from a day on, the old ones
kept, and which statuses stop its clock. The hours reach the deadline clocks
through the ``categories`` port: on the day they begin to count."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_zone
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import CategorySaved, Holds, TicketActor
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketChange,
    TicketCategory,
    TicketCategoryHours,
    TicketSettingsRow,
)
from dotmac_ticketing.ports import TicketingPorts, TicketingPortsNotInstalled
from dotmac_ticketing.ports import ticketing_ports as _installed
from dotmac_ticketing.rights import require_administer


def history(
    db: Session, *, scope: TenantScope, category_id: UUID
) -> tuple[TicketCategoryHours, ...]:
    """Every row, the newest day first."""
    return tuple(
        db.scalars(
            select(TicketCategoryHours)
            .where(
                TicketCategoryHours.tenant_id == scope.tenant_id,
                TicketCategoryHours.category_id == category_id,
            )
            .order_by(
                TicketCategoryHours.from_day.desc(), TicketCategoryHours.set_at.desc()
            )
        )
    )


def in_force(
    db: Session,
    *,
    scope: TenantScope,
    category_id: UUID,
    day: date,
    priority: str | None = None,
) -> TicketCategoryHours | None:
    """The row of this priority, or with none the category's own."""
    return next(
        (
            row
            for row in history(db, scope=scope, category_id=category_id)
            if row.from_day <= day and row.priority == priority
        ),
        None,
    )


def priorities_set(
    db: Session, *, scope: TenantScope, category_id: UUID, day: date
) -> tuple[TicketCategoryHours, ...]:
    """The rows in force of the priorities that have their own."""
    held: dict[str, TicketCategoryHours] = {}
    for row in history(db, scope=scope, category_id=category_id):
        if row.priority is not None and row.from_day <= day:
            held.setdefault(row.priority, row)
    return tuple(held.values())


def company_day(db: Session, tenant_id: UUID, now: datetime) -> date:
    """The day it is where the company is: hours count from its midnight."""
    return now.astimezone(company_zone(db, tenant_id)).date()


def note_retimed(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    actor: TicketActor,
    version: int,
    moved: Sequence[tuple[str, datetime | None, datetime | None]],
    at: datetime,
) -> None:
    """Say in the ticket's history that a change moved a deadline:
    ``(due_at or response_due_at, before, after)``."""

    def said(value: datetime | None) -> str | None:
        if value is None:
            return None
        zone = company_zone(db, scope.tenant_id)
        return value.astimezone(zone).strftime("%d %b %Y %H:%M")

    for line, (field, before, after) in enumerate(moved, start=1):
        db.add(
            TenantTicketChange(
                tenant_id=scope.tenant_id,
                ticket_id=ticket_id,
                field=field,
                old_value=said(before),
                new_value=said(after),
                reason=None,
                kind="change",
                effective_at=at,
                recorded_at=at,
                actor_kind=actor.kind,
                actor_id=actor.party_id,
                actor_email=actor.email,
                actor_code=actor.ref,
                origin="retimed",
                ticket_version=version,
                line_no=line,
            )
        )
    db.flush()


def record(
    db: Session,
    *,
    scope: TenantScope,
    category_id: UUID,
    from_day: date,
    response_hours: int | None,
    resolution_hours: int | None,
    set_by: UUID | None,
    now: datetime,
    priority: str | None = None,
) -> TicketCategoryHours:
    """Add a row. For the category itself a number left out keeps what counts on
    that day, and 0 is none. For one priority a number left out means as the
    category, and 0 means no deadline is promised."""
    held = (
        None
        if priority
        else in_force(db, scope=scope, category_id=category_id, day=from_day)
    )

    def kept(given: int | None, name: str) -> int | None:
        if given is None:
            return None if held is None else getattr(held, name)
        if given < 0:
            raise BadRequestError("hours cannot be negative")
        return given if priority else given or None

    row = TicketCategoryHours(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        category_id=category_id,
        from_day=from_day,
        priority=priority,
        response_hours=kept(response_hours, "response_hours"),
        resolution_hours=kept(resolution_hours, "resolution_hours"),
        set_by=set_by,
        set_at=now,
    )
    db.add(row)
    db.flush()
    return row


def set_hours(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    category_id: UUID,
    from_day: date,
    response_hours: int | None,
    resolution_hours: int | None,
    now: datetime,
    priority: str | None = None,
    ports: TicketingPorts | None = None,
) -> None:
    require_administer(actor, holds)
    if priority is None and response_hours is None and resolution_hours is None:
        raise BadRequestError("give the first answer hours, the solution hours or both")
    today = company_day(db, scope.tenant_id, now)
    if from_day < today:
        raise BadRequestError("hours count from today or a later day")
    category = db.get(TicketCategory, category_id)
    if category is None or category.tenant_id != scope.tenant_id:
        raise NotFoundError("the category was not found")
    row = record(
        db,
        scope=scope,
        category_id=category_id,
        from_day=from_day,
        response_hours=response_hours,
        resolution_hours=resolution_hours,
        set_by=actor.party_id,
        now=now,
        priority=priority,
    )
    if from_day <= today:
        _tell(db, scope, category, row, ports)
        row.told_at = now
        db.flush()


def due_categories(
    db: Session, *, scope: TenantScope, now: datetime
) -> tuple[UUID, ...]:
    """The categories with hours whose day has come and no clock was told of."""
    return tuple(
        db.scalars(
            select(TicketCategoryHours.category_id)
            .where(
                TicketCategoryHours.tenant_id == scope.tenant_id,
                TicketCategoryHours.told_at.is_(None),
                TicketCategoryHours.from_day <= company_day(db, scope.tenant_id, now),
            )
            .distinct()
        )
    )


def tell_due_hours(
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    category_id: UUID | None = None,
    ports: TicketingPorts | None = None,
) -> int:
    """Tell the clocks of hours whose day has come, of one category where said.
    Returns the categories told."""
    today = company_day(db, scope.tenant_id, now)
    only = (
        () if category_id is None else (TicketCategoryHours.category_id == category_id,)
    )
    due = db.scalars(
        select(TicketCategoryHours)
        .where(
            TicketCategoryHours.tenant_id == scope.tenant_id,
            TicketCategoryHours.told_at.is_(None),
            TicketCategoryHours.from_day <= today,
            *only,
        )
        .with_for_update(skip_locked=True)
    ).all()
    told = 0
    for category_id, priority in {(row.category_id, row.priority) for row in due}:
        category = db.get(TicketCategory, category_id)
        held = in_force(
            db, scope=scope, category_id=category_id, day=today, priority=priority
        )
        if category is not None and category.active and held is not None:
            _tell(db, scope, category, held, ports)
            told += 1
    for row in due:
        row.told_at = now
    db.flush()
    return told


def _tell(
    db: Session,
    scope: TenantScope,
    category: TicketCategory,
    hours: TicketCategoryHours,
    ports: TicketingPorts | None,
) -> None:
    if ports is None:
        try:
            ports = _installed()
        except TicketingPortsNotInstalled:
            return
    if ports.categories is None:
        return
    parent = (
        None
        if category.parent_id is None
        else db.get(TicketCategory, category.parent_id)
    )
    ports.categories.saved(
        db,
        scope,
        CategorySaved(
            category_id=category.id,
            code=category.code,
            parent_code=None if parent is None else parent.code,
            change="changed",
            active=category.active,
            version=category.version,
            response_hours=hours.response_hours,
            resolution_hours=hours.resolution_hours,
            hours_said=True,
            priority=hours.priority,
        ),
    )


def clock_stops(
    db: Session, *, scope: TenantScope, ticket_id: UUID
) -> dict[str, bool] | None:
    """Which waiting statuses stop the ticket's clock: by its category, and
    without one by the ticket settings. ``None`` when neither says."""
    row = db.execute(
        select(
            TicketCategory.stops_waiting,
            TicketCategory.stops_on_hold,
            TicketCategory.stops_pending,
        )
        .join(
            TenantTicket,
            (TenantTicket.category_id == TicketCategory.id)
            & (TenantTicket.tenant_id == TicketCategory.tenant_id),
        )
        .where(TenantTicket.tenant_id == scope.tenant_id, TenantTicket.id == ticket_id)
    ).one_or_none()
    if row is None:
        row = db.execute(
            select(
                TicketSettingsRow.stops_waiting,
                TicketSettingsRow.stops_on_hold,
                TicketSettingsRow.stops_pending,
            ).where(TicketSettingsRow.tenant_id == scope.tenant_id)
        ).one_or_none()
    if row is None:
        return None
    return {
        Status.WAITING_ON_CUSTOMER.value: row[0],
        Status.ON_HOLD.value: row[1],
        Status.PENDING.value: row[2],
    }


#: The statuses a ticket waits in, which a tick can stop the clock at.
_WAITING = (Status.WAITING_ON_CUSTOMER, Status.ON_HOLD, Status.PENDING)


def waiting_tickets(
    db: Session, *, scope: TenantScope, category_id: UUID
) -> tuple[tuple[UUID, str, str | None], ...]:
    """``(ticket, status, reason)`` of the category's tickets that wait now."""
    rows = db.execute(
        select(TenantTicket.id, TenantTicket.status, TenantTicket.status_reason)
        .where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.category_id == category_id,
            TenantTicket.status.in_([status.value for status in _WAITING]),
        )
        .order_by(TenantTicket.id)
    ).all()
    return tuple((row[0], row[1], row[2]) for row in rows)
