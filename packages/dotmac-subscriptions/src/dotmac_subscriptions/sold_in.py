"""Where a plan is sold. No region named: everywhere. It is refused only when
the plan's regions and the customer's are both known and really differ."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Final
from uuid import UUID

from dotmac_kernel.regions import Region
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import PlanRegion
from dotmac_subscriptions.settings import SOLD_IN_ENFORCED

#: ``(db, tenant_id, subscription_id, customer_id)``: the region of where the
#: customer is served from, or None. Bound by the application.
_REGION: list[Callable[[Session, UUID, UUID | None, UUID | None], UUID | None]] = []

NOT_SOLD_THERE: Final = "The plan isn't sold in this customer's region."


class Standing(StrEnum):
    fits = "fits"
    unknown = "unknown"
    outside = "outside"


def bind_customer_region(
    ask: Callable[[Session, UUID, UUID | None, UUID | None], UUID | None] | None,
) -> None:
    _REGION[:] = [] if ask is None else [ask]


def standing(
    db: Session,
    tenant_id: UUID,
    plan_id: UUID,
    subscription_id: UUID | None,
    customer_id: UUID | None,
    region_id: UUID | None = None,
) -> Standing:
    """``region_id``: the place asked about, where it is not where the service
    is now."""
    named = set(
        db.scalars(
            select(PlanRegion.region_id).where(
                PlanRegion.tenant_id == tenant_id,
                PlanRegion.offer_id == plan_id,
                PlanRegion.active.is_(True),
            )
        )
    )
    if not named:
        return Standing.fits
    region = region_id or (
        _REGION[0](db, tenant_id, subscription_id, customer_id) if _REGION else None
    )
    if region is None:
        return Standing.unknown
    seen: set[UUID] = set()
    while region is not None and region not in seen:
        if region in named:  # a region above counts
            return Standing.fits
        seen.add(region)
        region = db.scalar(
            select(Region.parent).where(
                Region.tenant_id == tenant_id, Region.id == region
            )
        )
    return Standing.outside


def refusal(
    db: Session,
    tenant_id: UUID,
    plan_id: UUID,
    subscription_id: UUID | None,
    customer_id: UUID | None,
    region_id: UUID | None = None,
) -> str | None:
    """Why the plan can't be sold to them; None: it can."""
    found = standing(db, tenant_id, plan_id, subscription_id, customer_id, region_id)
    if found is not Standing.outside or not resolve_value(
        db, SOLD_IN_ENFORCED.domain, SOLD_IN_ENFORCED.key, tenant_id=tenant_id
    ):
        return None
    return NOT_SOLD_THERE


__all__ = [
    "NOT_SOLD_THERE",
    "Standing",
    "bind_customer_region",
    "refusal",
    "standing",
]
