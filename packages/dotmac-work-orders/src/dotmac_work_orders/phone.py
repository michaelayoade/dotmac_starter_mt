"""What a contractor reads of the customer, and until when.

The planned day decides, never a button: somebody may press "On the way" weeks
early. A visit with no day shows nothing.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from uuid import UUID

from dotmac_kernel.display import company_zone
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import ColumnElement, and_
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import TERMINAL_STATUSES, Status
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import PHONE_DAYS

#: The customer's details: theirs to read only around the visit.
CUSTOMERS_OWN = ("contact_phone", "contact_name", "access_notes", "new_address")
#: A draft or a visit only offered is not yet theirs to see.
SHOWN_STATUSES = tuple(
    s.value for s in Status if s not in (Status.DRAFT, Status.OFFERED)
)
_OPEN = tuple(
    s.value
    for s in (Status.SCHEDULED, Status.DISPATCHED, Status.IN_PROGRESS, Status.PAUSED)
)
_CLOSED = tuple(s.value for s in TERMINAL_STATUSES)


def contractor_may_see(
    db: Session, tenant_id: UUID, now: datetime
) -> ColumnElement[bool]:
    """From the set number of company days before the planned day, to as many
    after it (a visit never closed), and only while the visit is open."""
    zone = company_zone(db, tenant_id)
    days = max(0, resolve(db, PHONE_DAYS, tenant_id=tenant_id))
    today = now.astimezone(zone).date()

    def start_of(shift: int) -> datetime:
        return datetime.combine(today + timedelta(days=shift), time(), zone)

    return and_(
        WorkOrder.status.in_(_OPEN),
        WorkOrder.scheduled_start >= start_of(-days),
        WorkOrder.scheduled_start < start_of(days + 1),
    )


def files_still_open(
    db: Session, tenant_id: UUID, now: datetime
) -> ColumnElement[bool]:
    """Files marked for them close with the visit."""
    return WorkOrder.status.notin_(_CLOSED)
