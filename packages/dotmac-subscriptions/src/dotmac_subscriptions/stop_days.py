"""What "Charge services" asks of subscriptions about the warning before a
prepaid stop: how many services it reaches, and the days as set."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.money import needs_period, refusals
from dotmac_subscriptions.settings import PREPAID_WARN_DAYS
from dotmac_subscriptions.statuses import SubscriptionStatus


class _Warning:
    def services(self, db: Session, tenant_id: UUID) -> int:
        found: Any = db.execute(
            select(SubscriptionContract.billing_account_id, func.count())
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.status == SubscriptionStatus.active,
                SubscriptionContract.charged_elsewhere.is_(False),
                SubscriptionContract.billing_account_id.is_not(None),
            )
            .group_by(SubscriptionContract.billing_account_id)
        ).all()
        total = 0
        for account, count in found:
            try:
                before_use = needs_period(db, tenant_id, account, datetime.now(UTC))
            except refusals():
                before_use = True  # can't be said: counted
            if before_use:
                total += count
        return total

    def numbers(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        days = int(resolve(db, PREPAID_WARN_DAYS, tenant_id=tenant_id))
        return [("Days of warning before a stop", str(days))]


WARNING: Final = _Warning()

__all__ = ["WARNING"]
