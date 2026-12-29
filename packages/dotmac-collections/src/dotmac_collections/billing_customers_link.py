"""Collections and billing, shown to customers: the customer with an overdue
invoice (``customers.risk_facts``) and the customer's own payment arrangements
(``customers.arrangements``). Runs exactly when all three run.

It asks the reader collections asks: only an account that pays after it is
invoiced ever owes, so a prepaid period that ended is never a debt here. No
amount is passed on. The partner codes are the ones customers already keeps.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_billing import account_briefs
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_collections.billing_link import _Debts, subject_ref_for
from dotmac_collections.models import PaymentArrangement


class Overdue:
    label = "Invoice overdue"
    right = "billing.invoice.read"
    numbers = ("overdue_days",)

    def __init__(self, debts: Any) -> None:
        self._debts = debts

    def found(
        self, db: Session, tenant_id: UUID, numbers: Sequence[int], now: datetime
    ) -> dict[UUID, tuple[str, date | None]]:
        limit = now - timedelta(days=numbers[0])
        oldest: dict[UUID, datetime] = {}
        for account_id in self._debts.accounts(db, tenant_id):
            for debt in self._debts.of_account(db, tenant_id, account_id, now):
                customer, due = debt["customer_id"], debt["due_at"]
                if customer is None or due >= limit:
                    continue
                if customer not in oldest or due < oldest[customer]:
                    oldest[customer] = due
        found = {}
        for customer, due in oldest.items():
            day = company_day(db, tenant_id, due)
            found[customer] = (f"An invoice was due on {day:%d %b %Y}", day)
        return found


class CustomerArrangements:
    right = "collections.arrangement.read"

    def of(
        self, db: Session, tenant_id: UUID, customer_id: UUID
    ) -> list[tuple[UUID, str]]:
        subjects = [
            subject_ref_for(account.id)
            for account in account_briefs(db, scope=TenantScope(tenant_id))
            if account.customer_id == customer_id
        ]
        rows = db.execute(
            select(
                PaymentArrangement.id,
                PaymentArrangement.arrangement_ref,
                PaymentArrangement.lifecycle,
                PaymentArrangement.proposed_at,
            )
            .where(
                PaymentArrangement.tenant_id == tenant_id,
                PaymentArrangement.subject_ref.in_(subjects),
            )
            .order_by(PaymentArrangement.proposed_at.desc())
        )
        return [
            (
                key,
                f"{ref} ({state}, proposed {company_day(db, tenant_id, at):%d %b %Y})",
            )
            for key, ref, state, at in rows
        ]


ARRANGEMENTS = CustomerArrangements()

module = ModuleManifest(
    code="collections_billing_customers",
    version="0.1.0",
    joins=("collections", "billing", "customers"),
    effects=("none",),
    job_package="dotmac_collections",
    contributions=(
        Contribution(
            "customers.risk_facts", Partner("money_flows.overdue", Overdue(_Debts()))
        ),
        Contribution(
            "customers.arrangements",
            Partner("money_flows.arrangements", CustomerArrangements()),
        ),
    ),
)

__all__ = ["CustomerArrangements", "Overdue", "module"]
