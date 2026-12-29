"""Planned visits, for the company calendar."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.display import company_zone
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder


class _Visits:
    label = "Visit"
    right = "work_orders.visit.read"

    def days(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[date, str]]:
        """By the company's day of the planned start."""
        zone = company_zone(db, tenant_id)
        rows = db.execute(
            select(WorkOrder.scheduled_start, WorkOrder.public_id, WorkOrder.title)
            .where(
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.active.is_(True),
                WorkOrder.status.not_in(
                    (Status.COMPLETED.value, Status.CANCELED.value)
                ),
                WorkOrder.scheduled_start >= datetime.combine(first, time(), zone),
                WorkOrder.scheduled_start
                < datetime.combine(last + timedelta(days=1), time(), zone),
            )
            .order_by(WorkOrder.scheduled_start)
            .limit(200)
        )
        return [
            (
                row.scheduled_start.astimezone(zone).date(),
                f"{row.public_id} {row.title}",
            )
            for row in rows
        ]


CALENDAR_VISITS: Final = Partner("work_orders.visits", _Visits())
