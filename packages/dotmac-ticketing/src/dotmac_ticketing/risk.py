"""A customer with many faults or tickets, for ``customers.risk_facts``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TenantTicket


class ManyTickets:
    label = "Many faults or tickets"
    right = "ticketing.read"
    numbers = ("tickets_count", "tickets_days")

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        at_least, days = numbers[0], max(numbers[1], 1)
        rows = db.execute(
            select(TenantTicket.customer_id, func.count())
            .where(
                TenantTicket.tenant_id == tenant_id,
                TenantTicket.customer_id.is_not(None),
                TenantTicket.deleted_at.is_(None),
                TenantTicket.created_at >= now - timedelta(days=days),
            )
            .group_by(TenantTicket.customer_id)
            .having(func.count() >= at_least)
        )
        return {
            customer: (f"{count} tickets in {days} days", None)
            for customer, count in rows
        }


MANY_TICKETS = ManyTickets()

__all__ = ["MANY_TICKETS", "ManyTickets"]
