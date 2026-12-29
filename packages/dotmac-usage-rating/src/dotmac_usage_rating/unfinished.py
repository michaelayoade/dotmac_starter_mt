"""What of one service's extra use is still this application's to finish, before
its charging is handed to another system (D-1229). A month belongs to one side,
whole: those that are over are asked here first; the running month and later are
the other system's. A month nobody can finish is not said."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import UUID

from dotmac_kernel.display import settings_display
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_money_flows import standing_charges
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_usage_rating.credits import key_of
from dotmac_usage_rating.models import (
    RatedUsageObligation,
    UsageAllowance,
    UsageMonth,
)
from dotmac_usage_rating.months import waiting
from dotmac_usage_rating.periods import month_of, use_port
from dotmac_usage_rating.settings import CHARGE_FROM, CHARGE_USAGE, GRACE_DAYS
from dotmac_usage_rating.unasked import bought_open, open_months


def _value(db: Session, tenant_id: UUID, spec: object) -> object:
    domain, key = spec.domain, spec.key  # type: ignore[attr-defined]
    return resolve_value(db, domain, key, tenant_id=tenant_id)


def _charged_from(db: Session, tenant_id: UUID) -> date | None:
    """The day extra use is charged here from; None: it is not."""
    if not _value(db, tenant_id, CHARGE_USAGE):
        return None
    try:
        return date.fromisoformat(str(_value(db, tenant_id, CHARGE_FROM)).strip())
    except ValueError:
        return None


def _last_over(db: Session, tenant_id: UUID, now: datetime) -> date:
    """The last day of the last month that is over, by the company's days."""
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    return today.replace(day=1) - timedelta(days=1)


def charged_up_to(
    db: Session, tenant_id: UUID, service_id: UUID, now: datetime
) -> date | None:
    """Where extra use of this service is charged here: the last day of it that
    stays here if it is handed over now; else None."""
    since = _charged_from(db, tenant_id)
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    if since is None or since > today:
        return None
    held = db.scalar(
        select(UsageAllowance.id)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == service_id,
        )
        .limit(1)
    )
    return None if held is None else _last_over(db, tenant_id, now)


def read_this_month(
    db: Session, tenant_id: UUID, service_id: UUID, now: datetime
) -> tuple[bool, str] | None:
    """``(whole, sentence)``: whether the running month's use of the service is
    read here from its first day, said before this application takes its
    charging (D-1300): a month not read whole is "not read" here and nobody asks
    it, while the other system stops at the month before. None where no use is
    counted here, or the service's month has no allowance that charges extra
    use (D-1320). Not known is not whole."""
    port = use_port()
    if port is None:
        return None
    today = now.astimezone(settings_display(db, tenant_id).timezone).date()
    first = today.replace(day=1)
    allowance = _allowance(db, tenant_id, service_id, first)
    if (
        allowance is None
        or allowance.most_extra_bytes == 0
        or allowance.price_per_gigabyte == 0
    ):
        return None
    since = port.first_read(db, tenant_id, service_id)
    start = port.countable_from(db, tenant_id)
    if since is not None and since <= first and (start is None or start <= first):
        return True, f"Use of {first:%B %Y} is read here from its first day."
    return False, (
        f"Use of {first:%B %Y} is NOT read here from its first day: its extra use "
        "would be asked by nobody. See to it before the service is handed over."
    )


def _allowance(
    db: Session, tenant_id: UUID, service_id: UUID, first: date
) -> UsageAllowance | None:
    """The allowance that month is worked out by, if any."""
    found = db.scalar(
        select(UsageAllowance)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == service_id,
            UsageAllowance.effective_from <= first,
        )
        .order_by(UsageAllowance.effective_from.desc())
        .limit(1)
    )
    if found is None or (found.ends_from is not None and first >= found.ends_from):
        return None
    return found


def _held(db: Session, tenant_id: UUID, service_id: UUID, first: date) -> bool:
    """Whether the month has an allowance that can be worked out."""
    return _allowance(db, tenant_id, service_id, first) is not None


def _not_worked_out(
    db: Session, tenant_id: UUID, service_id: UUID, since: date, now: datetime
) -> list[str]:
    port = use_port()
    if port is None:
        return []
    start = port.countable_from(db, tenant_id)
    last = month_of(_last_over(db, tenant_id, now))[0]
    listed = set(
        db.scalars(
            select(UsageMonth.period_start).where(
                UsageMonth.tenant_id == tenant_id,
                UsageMonth.service_id == service_id,
            )
        )
    )
    grace = timedelta(days=int(str(_value(db, tenant_id, GRACE_DAYS))))
    found = []
    for _, first in sorted(
        waiting(db, tenant_id, since, last, service_id=service_id),
        key=lambda each: each[1],
    ):
        if first in listed or (start is not None and first < start):
            continue
        if not _held(db, tenant_id, service_id, first):
            continue
        worked_from = month_of(first)[1] + timedelta(days=1) + grace
        found.append(
            f"Extra use of {first:%B %Y} is worked out from {worked_from:%d %B %Y}: "
            "hand it over after that."
        )
    return found


def _asked_open(db: Session, tenant_id: UUID, service_id: UUID) -> list[str]:
    """A charge asked and still open: after the handover nobody pays here, so
    the next try would drop it."""
    months = {
        key_of(row_id): date.fromisoformat(said.split(":")[1])
        for row_id, said in db.execute(
            select(RatedUsageObligation.id, RatedUsageObligation.usage_reference).where(
                RatedUsageObligation.tenant_id == tenant_id,
                RatedUsageObligation.usage_reference.like(f"{service_id}:%"),
            )
        )
    }
    if not months:
        return []
    return [
        f"Extra use of {first:%B %Y} is asked and not finished: have it paid, "
        "voided or withdrawn."
        for first in sorted(
            {months[key] for key in standing_charges(db, tenant_id, list(months))}
        )
    ]


def unfinished(
    db: Session, tenant_id: UUID, service_id: UUID, now: datetime
) -> list[str]:
    """Each thing of this service's use somebody can still finish here, in
    words. Where extra use is not charged here, only what was asked already."""
    since = _charged_from(db, tenant_id)
    if since is None:
        return _asked_open(db, tenant_id, service_id)
    found = _not_worked_out(db, tenant_id, service_id, since, now)
    found += _asked_open(db, tenant_id, service_id)
    open_month, askable = open_months()
    for first in db.scalars(
        select(UsageMonth.period_start)
        .where(
            UsageMonth.tenant_id == tenant_id,
            UsageMonth.service_id == service_id,
            UsageMonth.period_start >= since,
            *open_month,
            askable,
        )
        .order_by(UsageMonth.period_start)
    ):
        found.append(
            f"Extra use of {first:%B %Y} is not asked yet: ask it on Months of use."
        )
    if bought_open(db, tenant_id, service_id)[0]:
        found.append(
            "Bought data still waits: have it paid, or stop its charge (Bought data)."
        )
    return found


__all__ = ["charged_up_to", "read_this_month", "unfinished"]
