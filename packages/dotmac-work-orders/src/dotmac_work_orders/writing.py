"""The technician writes to the customer of their own visit. Whoever keeps the
conversations answers the port; without one nothing is offered."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import TERMINAL_STATUSES
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import PHONE_DAYS

_CLOSED = tuple(status.value for status in TERMINAL_STATUSES)

#: ``Partner(code, WritingRoad)``.
WRITE_POINT: Final = "work_orders.write_customer"


@dataclass(frozen=True, slots=True)
class WritingRoad:
    #: ``can(db, tenant_id, customer_id, ticket_id, at)``: a message can go now.
    can: Callable[[Session, UUID, UUID, UUID | None, datetime], bool]
    #: ``write(db, tenant_id, customer_id, ticket_id, body, ref, author, at,
    #: phone)``: whether it went. ``phone`` is the visit's contact, whose
    #: conversation comes first. It is never counted as the answer to them.
    write: Callable[..., bool]
    #: ``written(tenant_id, conversation_id, visit id column)``: in SQL, whether
    #: something there was written from that visit.
    written: Callable[..., Any]
    #: ``read(db, tenant_id, party_id, ticket_id, visit_id, phone, since, at)``:
    #: ``(when, author party or None for the customer, text)`` of the one
    #: conversation that belongs to the visit, since it was made, and the message
    #: its ticket came from. Never an internal note.
    read: Callable[..., list[tuple[datetime, bool, UUID | None, str]]]


def writing_road() -> WritingRoad | None:
    try:
        said: Any = active_contributions(WRITE_POINT)
    except ContributionError:
        return None
    return said[0].target if said else None


def _reads_until(row: WorkOrder, days: int, today: date, zone: Any) -> bool:
    """While the visit is open, then for the set number of company days after it
    was done. A cancelled one is closed with no day to count from: at once."""
    if row.status not in _CLOSED:
        return True
    done = row.completed_at
    return done is not None and today <= done.astimezone(zone).date() + timedelta(days)


def messages(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """What was said with the customer, on the page of one's own visit: only
    the person it is assigned to now reads it, without any right to the inbox."""
    road = writing_road()
    if road is None or viewer.audience != STAFF:
        return {}
    rows = db.scalars(
        sa.select(WorkOrder).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(ids),
            WorkOrder.installer_id == viewer.person_id,
            WorkOrder.customer_id.is_not(None),
        )
    ).all()
    if not rows:
        return {}
    zone = company_zone(db, scope.tenant_id)
    days = max(0, resolve(db, PHONE_DAYS, tenant_id=scope.tenant_id))
    now = datetime.now(UTC)
    out: dict[UUID, str] = {}
    for row in rows:
        if not _reads_until(row, days, now.astimezone(zone).date(), zone):
            continue
        said = road.read(
            db,
            scope.tenant_id,
            row.customer_id,
            row.ticket_id,
            row.id,
            row.contact_phone or "",
            row.created_at,
            now,
        )
        names = dict(
            db.execute(
                sa.select(Party.id, Party.display_name).where(
                    Party.tenant_id == scope.tenant_id,
                    Party.id.in_([who for _, _, who, _ in said if who]),
                )
            ).all()
        )
        if said:
            out[row.id] = "\n".join(
                f"{when.astimezone(zone):%d %b %H:%M} "
                f"{'Customer' if theirs else names.get(who, 'Us')}: "
                # a line break in a message must not look like a line of ours
                + (text.strip().replace("\n", "\n    ") or "(file)")
                for when, theirs, who, text in said
            )
    return out


def of_conversation(scope: Any, value: str) -> Any:
    """The visits something was written from in one conversation."""
    road = writing_road()
    mine = sa.select(WorkOrder.id).where(WorkOrder.tenant_id == scope.tenant_id)
    if road is None:
        return mine.where(sa.false())
    return mine.where(road.written(scope.tenant_id, UUID(value), WorkOrder.id))


__all__ = [
    "WRITE_POINT",
    "WritingRoad",
    "messages",
    "of_conversation",
    "writing_road",
]
