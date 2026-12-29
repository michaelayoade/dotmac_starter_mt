"""The declared actions of an allowance. Buying data is the same for staff and
the customer: it records the order; the run asks for its money."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import Act, Step
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_usage_rating.models import (
    AllowanceOrigin,
    TopUpState,
    UsageAllowance,
    UsageTopUp,
)
from dotmac_usage_rating.settings import CHARGE_USAGE

_GIGABYTE: Final = 1_000_000_000
_SIX: Final = Decimal("0.000001")


def _current(db: Session, tenant_id: UUID, allowance_id: UUID) -> dict[type, Any]:
    """Refused on an allowance a newer one has replaced. Reads only."""
    row = db.get(UsageAllowance, allowance_id)
    if row is not None and db.scalar(
        select(UsageAllowance.id)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == row.service_id,
            UsageAllowance.effective_from > row.effective_from,
        )
        .limit(1)
    ):
        raise ConflictError("A newer allowance replaced this one.", code="blocked")
    return {}


def _end(_locked: Any, record: Any, act: Act, now: datetime) -> tuple[()]:
    """This month stays as sold; from the next there is no allowance, so no
    extra use is charged and no cap applies. The plan's run leaves it so."""
    record.ends_from = (
        company_day(object_session(record), record.tenant_id, now).replace(day=28)
        + timedelta(days=4)
    ).replace(day=1)
    record.origin, record.reason = AllowanceOrigin.service, act.reason[:255]
    return ()


def _on_sale(db: Session, tenant_id: UUID, allowance_id: UUID) -> dict[type, Any]:
    """Also refused while extra data isn't charged."""
    spec = CHARGE_USAGE
    if not resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id):
        raise ConflictError("Extra data isn't on sale.", code="blocked")
    return _current(db, tenant_id, allowance_id)


def _buy(locked: Any, record: Any, act: Act, now: datetime) -> tuple[UsageTopUp]:
    gigabytes = int(act.values["gigabytes"])
    if gigabytes <= 0:
        raise ConflictError("Say how many gigabytes.", code="blocked")
    order_id = uuid4()
    return (
        UsageTopUp(
            id=order_id,
            tenant_id=locked.tenant_id,
            service_id=record.service_id,
            customer_id=record.customer_id,
            # the run sets the month by the organisation's own days
            period_start=company_day(
                object_session(record), record.tenant_id, now
            ).replace(day=1),
            bytes=gigabytes * _GIGABYTE,
            source_ref=f"order:{order_id}",
            state=TopUpState.ordered,
            price=(record.price_per_gigabyte * gigabytes).quantize(
                _SIX, rounding=ROUND_HALF_UP
            ),
            currency=record.currency,
            ordered_at=now,
        ),
    )


def _differ(
    locked: Any, record: Any, act: Act, now: datetime
) -> tuple[UsageAllowance, ...]:
    """A new allowance from this month on, so a closed month stays as it was."""
    included = int(act.values["included_gigabytes"]) * _GIGABYTE
    first = company_day(object_session(record), record.tenant_id, now).replace(day=1)
    if record.effective_from >= first:
        record.included_bytes = included
        record.origin, record.reason = AllowanceOrigin.service, act.reason[:255]
        return ()
    return (
        UsageAllowance(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            service_id=record.service_id,
            customer_id=record.customer_id,
            included_bytes=included,
            most_extra_bytes=record.most_extra_bytes,
            rule_id=record.rule_id,
            price_per_gigabyte=record.price_per_gigabyte,
            currency=record.currency,
            effective_from=first,
            origin=AllowanceOrigin.service,
            reason=act.reason[:255],
        ),
    )


def _rejoin(_locked: Any, record: Any, _act: Act, _now: datetime) -> tuple[()]:
    """The run writes what the plan includes over it."""
    record.origin, record.reason = AllowanceOrigin.plan, None
    record.ends_from = None
    return ()


BUY_STEP: Final = Step(writes=(UsageTopUp,), also=_on_sale, rule=_buy)
ALLOWANCE_STEPS: Final = {
    "buy_data": BUY_STEP,
    "differ": Step(also=_current, rule=_differ),
    "rejoin_plan": Step(also=_current, rule=_rejoin),
    "end_allowance": Step(also=_current, rule=_end),
}

__all__ = ["ALLOWANCE_STEPS", "BUY_STEP"]
