"""Which services are never stopped by itself for money.

The plan says it, one service may say otherwise with a reason. What would stop
a service reads this by reference and tells a person instead."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.statuses import ENDED


def never_stopped_for_money(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    own = db.scalar(
        select(SubscriptionContract.never_stopped).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
    )
    if own is not None:
        return bool(own)
    # the plan of the latest terms
    found = db.scalar(
        select(Offer.never_stopped)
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
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
        .order_by(SubscriptionContractVersion.version.desc())
        .limit(1)
    )
    return bool(found)


class _NeverByItself:
    """What collections asks before it stops by itself."""

    def never_by_itself(
        self, db: Session, tenant_id: UUID, account_id: UUID, customer_id: UUID
    ) -> bool:
        """True only where every running service the account pays is never
        stopped by itself for money: then nothing is warned or stopped. Where
        only some are, the account is chased and each marked service is kept on
        where it would be stopped (``never_stopped_for_money``)."""
        paid = db.scalars(
            select(SubscriptionContract.id).where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.billing_account_id == account_id,
                SubscriptionContract.status.notin_(ENDED),
            )
        ).all()
        return bool(paid) and all(
            never_stopped_for_money(db, tenant_id, item) for item in paid
        )


NEVER_BY_ITSELF = _NeverByItself()

__all__ = ["NEVER_BY_ITSELF", "never_stopped_for_money"]
