"""What a change request asks about plans, answered for service-changes at
``service_changes.plans``. Service-changes waits for the agreed day itself, so
a change asked here applies from the moment it is asked."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError, NotFoundError
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.open_to import NOT_OPEN, closed_to, open_plans
from dotmac_subscriptions.plan_change import (
    OTHER_FAMILY,
    change_plan,
    leaves_family,
    next_day,
    person_needed,
    planned_words,
)


class _Plans:
    def quote(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        *,
        plan_code: str | None,
        now: datetime,
        at_once: bool,
        words: Callable[..., str],
    ) -> tuple[str, datetime] | None:
        if subscription_id is None:
            return None if plan_code else ("", now)
        if plan_code is None:
            return "", now if at_once else next_day(db, tenant_id, subscription_id, now)
        try:
            return planned_words(
                db,
                tenant_id,
                subscription_id,
                plan_code,
                at_once=at_once,
                now=now,
                priced=words,
            )
        except (ConflictError, NotFoundError):
            return None

    def limit(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        plan_code: str,
    ) -> str:
        if subscription_id is not None and leaves_family(
            db, tenant_id, subscription_id, plan_code
        ):
            return OTHER_FAMILY
        return ""

    def person(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        money: str,
    ) -> str:
        """Why a change the customer asks for is decided by staff whatever the
        limits, else ""."""
        if subscription_id is None:
            return ""
        return person_needed(db, tenant_id, subscription_id, money)

    def lapsed(self, db: Session, tenant_id: UUID, request_id: UUID) -> bool:
        return bool(
            db.scalar(
                select(SubscriptionPlanChange.id).where(
                    SubscriptionPlanChange.tenant_id == tenant_id,
                    SubscriptionPlanChange.request == str(request_id),
                    SubscriptionPlanChange.state == "lapsed",
                )
            )
        )

    def offered(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> list[tuple[str, str]]:
        """The plans the customer of this subscription may choose themselves,
        where they are served, other than the one held."""
        contract = db.get(SubscriptionContract, subscription_id)
        if contract is None or contract.tenant_id != tenant_id:
            return []
        held = self._held(db, tenant_id, subscription_id)
        return [
            (plan.code, plan.name)
            for plan in open_plans(
                db,
                tenant_id,
                contract.customer_id,
                subscription_id=subscription_id,
                by_customer=True,
            )
            if plan.code != held
        ]

    def closed(
        self, db: Session, tenant_id: UUID, subscription_id: UUID, plan_code: str
    ) -> str:
        """Why the customer may not choose it, else ""."""
        contract = db.get(SubscriptionContract, subscription_id)
        plan = db.scalar(
            select(Offer).where(Offer.tenant_id == tenant_id, Offer.code == plan_code)
        )
        if contract is None or contract.tenant_id != tenant_id or plan is None:
            return NOT_OPEN
        return (
            closed_to(
                db,
                tenant_id,
                plan,
                contract.customer_id,
                subscription_id=subscription_id,
                by_customer=True,
            )
            or ""
        )

    def _held(self, db: Session, tenant_id: UUID, subscription_id: UUID) -> str | None:
        return db.scalar(
            select(Offer.code)
            .join(OfferVersion, OfferVersion.offer_id == Offer.id)
            .join(
                SubscriptionContractLine,
                SubscriptionContractLine.offer_version_id == OfferVersion.id,
            )
            .join(
                SubscriptionContractVersion,
                SubscriptionContractVersion.id
                == SubscriptionContractLine.contract_version_id,
            )
            .where(
                Offer.tenant_id == tenant_id,
                SubscriptionContractVersion.contract_id == subscription_id,
                SubscriptionContractVersion.state == "effective",
            )
            .limit(1)
        )

    def can_change(self) -> bool:
        return True

    def change(
        self,
        db: Session,
        tenant_id: UUID,
        request_id: UUID,
        *,
        subscription_id: UUID | None,
        plan_code: str,
        confirmed_at: datetime,
        actor_ref: str,
        now: datetime,
        reason: str = "",
    ) -> str:
        if subscription_id is None:
            return "Waiting: this service has no subscription"
        try:
            said = change_plan(
                db,
                tenant_id,
                subscription_id,
                plan_code,
                at_once=True,
                request=str(request_id),
                actor=actor_ref,
                now=now,
                outside_family=reason,
            )
        except (ConflictError, NotFoundError) as error:
            return f"Waiting: {error}"
        if said.waiting:
            return (
                f"Waiting: the difference of {said.currency} {said.due_now:.2f} "
                "before tax is to be paid"
            )
        return ""


PLANS: Final = _Plans()

__all__ = ["PLANS"]
