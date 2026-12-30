"""A service's allowance follows its plan. What a plan includes and what a
gigabyte costs are records with a from-day; a service that differs keeps its own
until somebody puts it back on the plan. A closed month is never rewritten."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_usage_rating.models import (
    AllowanceOrigin,
    PlanAllowance,
    RatingRule,
    UsageAllowance,
)


def price_at(
    db: Session, tenant_id: UUID, code: str, day: date, zone: tzinfo = UTC
) -> RatingRule | None:
    """The price of that code in force on ``day`` as ``zone`` counts days."""
    end = datetime.combine(day + timedelta(days=1), time(), tzinfo=zone).astimezone(UTC)
    return db.scalar(
        select(RatingRule)
        .where(
            RatingRule.tenant_id == tenant_id,
            RatingRule.code == code,
            RatingRule.effective_from < end,
        )
        .order_by(RatingRule.effective_from.desc())
        .limit(1)
    )


def follow_plan(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    customer_id: UUID,
    plan_id: UUID,
    today: date,
    zone: tzinfo = UTC,
) -> bool:
    """Give the service what its plan includes, from this month on. Whether
    anything changed."""
    first = today.replace(day=1)
    latest = db.scalar(
        select(UsageAllowance)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == service_id,
        )
        .order_by(UsageAllowance.effective_from.desc())
        .limit(1)
        .with_for_update()
    )
    if latest is not None and latest.origin == AllowanceOrigin.service:
        return False
    plan = db.scalar(
        select(PlanAllowance)
        .where(
            PlanAllowance.tenant_id == tenant_id,
            PlanAllowance.plan_id == plan_id,
            PlanAllowance.effective_from <= today,
        )
        .order_by(PlanAllowance.effective_from.desc())
        .limit(1)
    )
    # the month's price is the one of its first day; a code first priced later is
    # shown with that price and the month is listed as having none
    rule = None
    if plan is not None:
        rule = price_at(db, tenant_id, plan.price_code, first, zone) or price_at(
            db, tenant_id, plan.price_code, today, zone
        )
    if plan is None or rule is None:
        return False
    held = {
        "customer_id": customer_id,
        "included_bytes": plan.included_bytes,
        "most_extra_bytes": plan.most_extra_bytes,
        "rule_id": rule.id,
        "price_per_gigabyte": rule.unit_price,
        "currency": rule.currency,
    }
    if latest is not None and all(
        getattr(latest, name) == value for name, value in held.items()
    ):
        return False
    if latest is None or latest.effective_from < first:
        latest = UsageAllowance(
            id=uuid4(),
            tenant_id=tenant_id,
            service_id=service_id,
            effective_from=first,
        )
        db.add(latest)
    for name, value in held.items():
        setattr(latest, name, value)
    db.flush()
    return True


__all__ = ["follow_plan", "price_at"]
