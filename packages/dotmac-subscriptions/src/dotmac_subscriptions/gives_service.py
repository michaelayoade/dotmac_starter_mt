"""Which subscriptions are to a plan whose family gives a service."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    PlanFamily,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.statuses import ENDED


def needing_a_service(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    """(subscription, kind of service) of those running whose plan's family says
    one is needed. Whether it has one is the asker's to know."""
    rows = db.execute(
        select(SubscriptionContract.id, PlanFamily.service_kind)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.contract_id == SubscriptionContract.id,
        )
        .join(
            SubscriptionContractLine,
            SubscriptionContractLine.contract_version_id
            == SubscriptionContractVersion.id,
        )
        .join(
            OfferVersion,
            OfferVersion.id == SubscriptionContractLine.offer_version_id,
        )
        .join(Offer, Offer.id == OfferVersion.offer_id)
        .join(PlanFamily, PlanFamily.id == Offer.family_id)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.status.not_in((*ENDED, "disabled")),
            SubscriptionContractVersion.state == "effective",
            PlanFamily.service_kind.is_not(None),
            PlanFamily.service_kind != "",
        )
        .distinct()
    )
    return [(row[0], str(row[1])) for row in rows]


__all__ = ["needing_a_service"]
