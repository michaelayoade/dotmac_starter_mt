"""The plan each subscription is on, for ``customers.service_plans``."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)


class Plans:
    def plans(self, db: Session, tenant_id: UUID) -> dict[UUID, tuple[UUID, str]]:
        """``subscription -> (plan, plan name)``."""
        rows = db.execute(
            select(SubscriptionContractVersion.contract_id, Offer.id, Offer.name)
            .join(
                SubscriptionContractLine,
                (
                    SubscriptionContractLine.tenant_id
                    == SubscriptionContractVersion.tenant_id
                )
                & (
                    SubscriptionContractLine.contract_version_id
                    == SubscriptionContractVersion.id
                ),
            )
            .join(
                OfferVersion,
                OfferVersion.id == SubscriptionContractLine.offer_version_id,
            )
            .join(Offer, Offer.id == OfferVersion.offer_id)
            .where(SubscriptionContractVersion.tenant_id == tenant_id)
            # the newest version is read last and stands
            .order_by(SubscriptionContractVersion.version)
        )
        return {contract: (plan, name) for contract, plan, name in rows}


SERVICE_PLANS = Plans()

__all__ = ["SERVICE_PLANS", "Plans"]
