"""A customer whose service ends soon, for ``customers.risk_facts``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import SubscriptionContract


class EndingSoon:
    label = "Service ends soon"
    right = "subscriptions.subscription.read"
    numbers = ("ending_days",)

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        today = company_day(db, tenant_id, now)
        rows = db.execute(
            select(
                SubscriptionContract.customer_id,
                SubscriptionContract.service_number,
                SubscriptionContract.planned_on,
            )
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.customer_id.is_not(None),
                SubscriptionContract.planned_step == "end",
                SubscriptionContract.planned_on >= today,
                SubscriptionContract.planned_on <= today + timedelta(days=numbers[0]),
            )
            .order_by(SubscriptionContract.planned_on.desc())
        )
        # the soonest is read last and stands
        return {
            customer: (f"{number or 'A service'} ends on {day:%d %b %Y}", day)
            for customer, number, day in rows
        }


ENDING = EndingSoon()

__all__ = ["ENDING", "EndingSoon"]
