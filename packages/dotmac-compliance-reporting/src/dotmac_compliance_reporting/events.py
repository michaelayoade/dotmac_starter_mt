"""Events of other modules that duties are counted from."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.messaging.relay import ClaimedEvent
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import calendar


def invoice_made(event: ClaimedEvent, db: Session) -> None:
    """Billing's document fact of an issued invoice. A correction or a credit
    note starts no duty."""
    fact = event.payload
    if fact.get("document_kind") != "invoice" or fact.get("document_state") != "issued":
        return
    calendar.record_event(
        db,
        tenant_id=event.tenant_id,
        word="invoice_made",
        on=company_day(
            db, event.tenant_id, datetime.fromisoformat(str(fact["issued_at"]))
        ),
        subject=str(fact["invoice_id"]),
    )


def _today(db: Session, tenant_id: UUID) -> date:
    return datetime.now(UTC).astimezone(company_zone(db, tenant_id)).date()


def employee_hired(event: ClaimedEvent, db: Session) -> None:
    """Counted from the first working day on or after the start date; from the
    day it arrives where the event names none."""
    said = event.payload.get("start_date")
    if said:
        days = calendar.work_days(db, event.tenant_id)
        on = days.move(date.fromisoformat(str(said)), "after")
    else:
        on = _today(db, event.tenant_id)
    calendar.record_event(
        db,
        tenant_id=event.tenant_id,
        word="employee_hired",
        on=on,
        subject=str(event.payload["employee_id"]),
    )


def month_closed(event: ClaimedEvent, db: Session) -> None:
    """Counted from the closing; a month reopened and closed again keeps the
    duty it has."""
    calendar.record_event(
        db,
        tenant_id=event.tenant_id,
        word="month_closed",
        on=_today(db, event.tenant_id),
        subject=str(event.payload["period_id"]),
        once=True,
    )
