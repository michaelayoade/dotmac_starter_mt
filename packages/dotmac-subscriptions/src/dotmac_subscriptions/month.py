"""What subscriptions says before a month closes: the voided periods somebody
said not to bill. Information only: nothing clears it, so it never blocks."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.bill_on import CHOOSE, waiting
from dotmac_subscriptions.charges import company_midnight
from dotmac_subscriptions.models import SubscriptionContract, SubscriptionLineCharge
from dotmac_subscriptions.settings import MONTH_NOT_BILLED


class _NotBilled:
    code = "subscription_periods_not_billed"
    label = "Periods voided and not billed again"
    right = "subscriptions.subscription.read"
    level = MONTH_NOT_BILLED

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """Answered in the month."""
        rows = db.execute(
            select(SubscriptionContract, SubscriptionLineCharge.void_why)
            .join(
                SubscriptionLineCharge,
                SubscriptionLineCharge.contract_id == SubscriptionContract.id,
            )
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.void_again.is_(False),
                SubscriptionLineCharge.void_at
                >= company_midnight(db, tenant_id, first),
                SubscriptionLineCharge.void_at
                < company_midnight(db, tenant_id, last + timedelta(days=1)),
            )
            .order_by(SubscriptionLineCharge.void_at)
        )
        return [
            (
                f"{service.service_number or service.description}: {why}",
                "subscriptions.subscription",
                str(service.id),
            )
            for service, why in rows
        ]


class _Credited:
    """Periods credited in full in the month, and every line that waits for a
    person since one was, until the service is ended."""

    code = "subscription_periods_credited"
    label = "Periods credited in full, or voided with no answer"
    right = "subscriptions.subscription.read"
    level = MONTH_NOT_BILLED

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        opens = company_midnight(db, tenant_id, first)
        closes = company_midnight(db, tenant_id, last + timedelta(days=1))
        rows = db.execute(
            select(SubscriptionContract, SubscriptionLineCharge)
            .join(
                SubscriptionLineCharge,
                SubscriptionLineCharge.contract_id == SubscriptionContract.id,
            )
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.credit_at >= opens,
                SubscriptionLineCharge.credit_at < closes,
            )
            .order_by(SubscriptionLineCharge.credit_at)
        )
        rows = [(service, row) for service, row in rows]
        # those still waiting since an earlier month stay on the list
        rows += [
            (service, row)
            for service, row in waiting(db, tenant_id)
            if row.credit_at < opens
        ]
        found = []
        for service, row in rows:
            name = service.service_number or service.description
            said = f"{name}: {row.credit_why or 'credited'}"
            if row.credit_left:
                said += f"; {CHOOSE}"
            found.append((said, "subscriptions.subscription", str(service.id)))
        return found


MONTH_ITEMS: Final = Partner("subscriptions", _NotBilled())
CREDITED_ITEMS: Final = Partner("subscriptions.credited", _Credited())
