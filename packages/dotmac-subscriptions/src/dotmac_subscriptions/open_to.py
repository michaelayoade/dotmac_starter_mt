"""Which plans are open to one customer in one place: the picker, a public list
and a quote all ask here, and the choice is checked again when it is saved.

A plan is open when it is on sale, is not an add-on, is ticked for customers
where the customer chooses, names them or their reseller where it names anybody,
and is sold in the place's region."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.lists import ListContext
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import Offer, OfferVersion, PlanOnlyFor
from dotmac_subscriptions.sold_in import refusal

NOT_OPEN: Final = "This plan isn't offered to this customer."

#: ``reseller_of(db, tenant_id, customer_id)``: their reseller's account, or
#: None; ``resellers(db, tenant_id)``: ``(account, name)``. Bound by the
#: application where there are resellers.
_OF: list[Callable[[Session, UUID, UUID], UUID | None]] = []
_ALL: list[Callable[[Session, UUID], list[tuple[UUID, str]]]] = []


def bind_resellers(
    reseller_of: Callable[[Session, UUID, UUID], UUID | None],
    resellers: Callable[[Session, UUID], list[tuple[UUID, str]]],
) -> None:
    _OF[:], _ALL[:] = [reseller_of], [resellers]


def reseller_options(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    found = _ALL[0](ctx.db, ctx.tenant_id) if _ALL else []
    return tuple((str(key), name) for key, name in found)


def name_only_for(
    ctx: ListContext,
    plan_id: UUID,
    *,
    customer_id: UUID | None = None,
    reseller_id: UUID | None = None,
    reseller: str | None = None,
) -> None:
    """Name one for the plan; one switched off before is switched on again."""
    row = ctx.db.scalar(
        select(PlanOnlyFor).where(
            PlanOnlyFor.tenant_id == ctx.tenant_id,
            PlanOnlyFor.offer_id == plan_id,
            PlanOnlyFor.customer_id == customer_id,
            PlanOnlyFor.reseller_id == reseller_id,
        )
    )
    if row is None:
        ctx.db.add(
            PlanOnlyFor(
                tenant_id=ctx.tenant_id,
                offer_id=plan_id,
                customer_id=customer_id,
                reseller_id=reseller_id,
                reseller=reseller,
            )
        )
    else:
        row.active = True
    ctx.db.flush()


def open_to_everybody(ctx: ListContext, plan_id: UUID) -> None:
    """Remove the plan's list of names: a person's own, confirmed word."""
    for row in ctx.db.scalars(
        select(PlanOnlyFor).where(
            PlanOnlyFor.tenant_id == ctx.tenant_id, PlanOnlyFor.offer_id == plan_id
        )
    ).all():
        ctx.db.delete(row)
    ctx.db.flush()


def _named(
    db: Session, tenant_id: UUID, plan_id: UUID, customer_id: UUID | None
) -> bool:
    """Whether the plan's names let them in: no list, or they or their reseller
    are on it. A list whose names are all switched off lets nobody in."""
    listed = db.scalars(
        select(PlanOnlyFor).where(
            PlanOnlyFor.tenant_id == tenant_id,
            PlanOnlyFor.offer_id == plan_id,
        )
    ).all()
    rows = [row for row in listed if row.active]
    if not listed:
        return True
    if customer_id is None:
        return False
    reseller = _OF[0](db, tenant_id, customer_id) if _OF else None
    return any(
        row.customer_id == customer_id
        or (reseller is not None and row.reseller_id == reseller)
        for row in rows
    )


def closed_to(
    db: Session,
    tenant_id: UUID,
    plan: Offer,
    customer_id: UUID | None,
    *,
    subscription_id: UUID | None = None,
    region_id: UUID | None = None,
    by_customer: bool = True,
) -> str | None:
    """Why the plan is not open to them there; None: it is. ``by_customer``:
    they choose it themselves, so it must be ticked for that."""
    now = datetime.now(UTC)
    on_sale = db.scalar(
        select(OfferVersion.id)
        .where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.offer_id == plan.id,
            OfferVersion.state == "published",
            OfferVersion.effective_from <= now,
            or_(
                OfferVersion.effective_until.is_(None),
                OfferVersion.effective_until > now,
            ),
        )
        .limit(1)
    )
    if (
        plan.tenant_id != tenant_id
        or plan.status != "published"
        or plan.is_add_on
        or on_sale is None
        or (by_customer and not plan.customers_may_choose)
        or not _named(db, tenant_id, plan.id, customer_id)
    ):
        return NOT_OPEN
    return refusal(db, tenant_id, plan.id, subscription_id, customer_id, region_id)


def open_plans(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID | None,
    *,
    subscription_id: UUID | None = None,
    region_id: UUID | None = None,
    by_customer: bool = True,
) -> list[Offer]:
    """The plans open to them there, by name. No customer: the public list."""
    plans = db.scalars(
        select(Offer)
        .where(Offer.tenant_id == tenant_id, Offer.status == "published")
        .order_by(Offer.name, Offer.code)
    )
    return [
        plan
        for plan in plans
        if closed_to(
            db,
            tenant_id,
            plan,
            customer_id,
            subscription_id=subscription_id,
            region_id=region_id,
            by_customer=by_customer,
        )
        is None
    ]


__all__ = [
    "NOT_OPEN",
    "bind_resellers",
    "closed_to",
    "name_only_for",
    "open_plans",
    "open_to_everybody",
    "reseller_options",
]
