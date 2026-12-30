"""Extra use of a closed period, and asking for its money.

A period is a calendar month of the company's days. It is worked out only after
it is closed, over its whole use, with its allowance, its top-ups and the price
of that period. Use that arrives later gives the difference, never the whole
again. A month is worked out over the use that
was confirmed; days not read hold up nothing. A settled month, also one settled at
nothing, or invoiced, is never rated higher: the difference is shown, and a person
decides about a credit. Charging goes through money
flows only, starts switched off, needs the day to charge from, and leaves a
prepaid account alone unless the company says otherwise."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Protocol, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.display import settings_display
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_money_flows import charge_state
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.contracts import Conflict, RateUsage
from dotmac_usage_rating.credits import differs, give_back, key_of, settled_at
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    MonthState,
    RatedUsageObligation,
    RatingRule,
    TopUpState,
    UsageAllowance,
    UsageMonth,
    UsageTopUp,
)
from dotmac_usage_rating.plans import price_at
from dotmac_usage_rating.service import rate_usage
from dotmac_usage_rating.settings import MONTHS_BACK

GIGABYTE: Final = Decimal(1_000_000_000)
_SIX: Final = Decimal("0.000001")


class UseCounted(Protocol):
    """How much was counted. The application binds it to the usage module."""

    def used_bytes(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> int | None:
        """The confirmed use. ``None``: nothing counts here."""
        ...

    def services(self, db: Session, tenant_id: UUID) -> list[UUID]: ...

    def others_days(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        first: date,
        last: date,
    ) -> list[date]:
        """The days whose use is another customer's."""
        ...

    def countable_from(self, db: Session, tenant_id: UUID) -> date | None:
        """The first month use may be charged for; None: any."""
        ...

    def read_up_to(self, db: Session, tenant_id: UUID) -> datetime | None:
        """How far the session reports were read; None: nothing was read."""
        ...

    def first_read(self, db: Session, tenant_id: UUID, service_id: UUID) -> date | None:
        """The day of the first reading held of the service; None: none."""
        ...

    def unclear_bytes(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> int:
        """Use on those days that could not be confirmed, so is nobody's."""
        ...

    def unread_days(
        self, db: Session, tenant_id: UUID, service_id: UUID, first: date, last: date
    ) -> list[date]:
        """The days that were not read."""
        ...


@dataclass(frozen=True, slots=True)
class Payer:
    billing_account_id: UUID
    tax_category: str
    price_includes_tax: bool
    prepaid: bool
    #: Whose account that is; without it no use is theirs.
    customer_id: UUID | None = None
    #: Use before this day was charged by another system and is never asked here.
    since: date | None = None
    #: The month charging moved here in, where a person said at the handover that
    #: nobody charges its extra use.
    nobody_for: date | None = None


class Payers(Protocol):
    def payer(self, db: Session, tenant_id: UUID, service_id: UUID) -> Payer | None: ...

    def elsewhere(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        """Whether another system charges the service: nobody pays here, and
        nothing of it waits for a payer (D-1230)."""
        ...

    def plan_id(self, db: Session, tenant_id: UUID, code: str) -> UUID | None:
        """The plan of that code."""
        ...

    def planned(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, UUID, UUID]]:
        """(service, customer, plan) of every service that has a plan."""
        ...


#: One link gives each, where services and what they depend on run.
USE_POINT: Final = "usage_rating.use"
PAYERS_POINT: Final = "usage_rating.payers"

_USE: list[UseCounted] = []
_PAYERS: list[Payers] = []


def bind_use(port: UseCounted | None) -> None:
    _USE[:] = [] if port is None else [port]


def bind_payers(port: Payers | None) -> None:
    _PAYERS[:] = [] if port is None else [port]


def _given(point: str) -> object:
    try:
        return partner(point)
    except ContributionError:
        return None


def use_port() -> UseCounted | None:
    """The bound one wins; else the running link's."""
    return _USE[0] if _USE else cast("UseCounted | None", _given(USE_POINT))


def payer_port() -> Payers | None:
    return _PAYERS[0] if _PAYERS else cast("Payers | None", _given(PAYERS_POINT))


def charged_by_others(db: Session, tenant_id: UUID, service_id: UUID) -> bool:
    ask = getattr(payer_port(), "elsewhere", None)
    return bool(ask and ask(db, tenant_id, service_id))


def month_of(day: date) -> tuple[date, date]:
    first = day.replace(day=1)
    after = (first + timedelta(days=32)).replace(day=1)
    return first, after - timedelta(days=1)


def closed(last: date, now: datetime, zone: ZoneInfo, grace_days: int) -> bool:
    end = datetime.combine(last + timedelta(days=1), time(), tzinfo=zone)
    return now >= end + timedelta(days=grace_days)


def extra_gigabytes(
    used: int, *, included: int, topped: int, most_extra: int | None
) -> Decimal:
    extra = max(used - included - topped, 0)
    if most_extra is not None:
        extra = min(extra, most_extra)
    return (Decimal(extra) / GIGABYTE).quantize(_SIX, rounding=ROUND_HALF_UP)


def reference(service_id: UUID, first: date, number: int) -> str:
    return f"{service_id}:{first.isoformat()}:{number}"


def rated_for(
    db: Session, tenant_id: UUID, service_id: UUID, first: date
) -> tuple[Decimal, int]:
    """Gigabytes already rated for the period, and how many times."""
    total, count = db.execute(
        select(
            func.coalesce(func.sum(RatedUsageObligation.quantity), 0),
            func.count(),
        ).where(
            RatedUsageObligation.tenant_id == tenant_id,
            RatedUsageObligation.usage_reference.like(
                f"{service_id}:{first.isoformat()}:%"
            ),
        )
    ).one()
    return Decimal(total).quantize(_SIX), int(count)


@dataclass(frozen=True, slots=True)
class PeriodAnswer:
    #: rated | nothing | no_allowance | not_known | needs_credit | credited |
    #: behind (our own reading of the reports has not passed its end) |
    #: two_customers (another's use in the month: a person's) |
    #: differs (invoiced, and counted otherwise: a person's to settle)
    status: str
    obligation_id: UUID | None = None


#: The two ways a month split by a handover can count the included data: the days
#: before the day used it first, or it stands whole for the days from the day.
AFTER_THEM: Final = "after_them"
DAYS_ALONE: Final = "days_alone"


def charged_here_from(db: Session, tenant_id: UUID, service_id: UUID) -> date | None:
    """The first day of use charged here, where charging was handed over."""
    port = payer_port()
    payer = None if port is None else port.payer(db, tenant_id, service_id)
    return None if payer is None else getattr(payer, "since", None)


def nobody_charges(db: Session, tenant_id: UUID, service_id: UUID) -> date | None:
    """The month a person said nobody charges, where charging was handed over."""
    port = payer_port()
    payer = None if port is None else port.payer(db, tenant_id, service_id)
    return None if payer is None else getattr(payer, "nobody_for", None)


def worked(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    *,
    lock: bool = True,
    choice: str | None = None,
) -> tuple[UsageAllowance, RatingRule, Decimal] | str:
    """The extra gigabytes of a month as counted now, with what prices it; else
    the word why there is none."""
    first, last = month_of(first)
    since = charged_here_from(db, tenant_id, service_id)
    if since is not None and since > last:
        return "elsewhere"  # all of it was charged by another system
    held = (
        select(UsageAllowance)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == service_id,
            UsageAllowance.effective_from <= first,
        )
        .order_by(UsageAllowance.effective_from.desc())
        .limit(1)
    )
    allowance = db.scalar(held.with_for_update() if lock else held)
    if allowance is None or (
        allowance.ends_from is not None and first >= allowance.ends_from
    ):
        return "no_allowance"
    port = use_port()
    start = None if port is None else port.countable_from(db, tenant_id)
    if start is not None and first < start:
        return "not_known"  # counted by the rule from before the upgrade
    if since is not None and since >= first:
        # charging moved here in this month and a person said at the handover
        # that nobody charges it
        if nobody_charges(db, tenant_id, service_id) == first:
            return "elsewhere"
    used = (
        None
        if port is None
        else port.used_bytes(db, tenant_id, service_id, first, last)
    )
    if used is None:
        return "not_known"
    assert port is not None
    if port.others_days(db, tenant_id, service_id, allowance.customer_id, first, last):
        return "two_customers"
    rule = db.scalar(
        select(RatingRule).where(
            RatingRule.tenant_id == tenant_id, RatingRule.id == allowance.rule_id
        )
    )
    if rule is None:
        return "no_allowance"
    zone = settings_display(db, tenant_id).timezone
    # an agreed price never moves: an own allowance keeps the one it holds
    priced = (
        rule
        if allowance.origin == AllowanceOrigin.service
        else price_at(db, tenant_id, rule.code, first, zone)
    )
    topped = db.scalar(
        select(func.coalesce(func.sum(UsageTopUp.bytes), 0)).where(
            UsageTopUp.tenant_id == tenant_id,
            UsageTopUp.service_id == service_id,
            UsageTopUp.period_start == first,
            UsageTopUp.state == TopUpState.usable,
        )
    )

    def extra_of(counted: int) -> Decimal:
        return extra_gigabytes(
            counted,
            included=allowance.included_bytes,
            topped=int(topped or 0),
            most_extra=allowance.most_extra_bytes,
        )

    extra = extra_of(used)
    if since is not None and since > first:
        # no rule splits an allowance for part of a month: two figures, and
        # where they differ a person says which; neither is guessed
        before = port.used_bytes(
            db, tenant_id, service_id, first, since - timedelta(days=1)
        )
        alone = port.used_bytes(db, tenant_id, service_id, since, last)
        if before is None or alone is None:
            return "not_known"
        figures = {
            AFTER_THEM: extra - extra_of(before),
            DAYS_ALONE: extra_of(alone),
        }
        if figures[AFTER_THEM] == figures[DAYS_ALONE]:
            extra = figures[AFTER_THEM]
        else:
            choice = choice or db.scalar(
                select(UsageMonth.part_month_choice).where(
                    UsageMonth.tenant_id == tenant_id,
                    UsageMonth.service_id == service_id,
                    UsageMonth.period_start == first,
                )
            )
            if choice not in figures:
                return "part_month"
            extra = figures[choice]
    if priced is not None and priced.effective_until is not None:
        until = _aware(priced.effective_until)
        if until <= _priced_from(priced, first, zone):
            priced = None
    if priced is None and extra:
        return "no_price"
    return allowance, priced or rule, extra


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _priced_from(rule: RatingRule, first: date, zone: tzinfo) -> datetime:
    """The month's stamp: its first moment, or where the price begins later on
    that first day."""
    start = datetime.combine(first, time(), tzinfo=zone).astimezone(UTC)
    return max(start, _aware(rule.effective_from))


def late_from(db: Session, tenant_id: UUID, today: date) -> date:
    """The oldest month charged by itself: so many months before the last one
    that is over."""
    month = month_of(today.replace(day=1) - timedelta(days=1))[0]
    back = int(
        str(resolve_value(db, MONTHS_BACK.domain, MONTHS_BACK.key, tenant_id=tenant_id))
    )
    for _ in range(back):
        month = month_of(month - timedelta(days=1))[0]
    return month


def billed(db: Session, tenant_id: UUID, service_id: UUID, first: date) -> bool:
    """Whether extra use of the month has been asked for."""
    return any(
        charge_state(db, tenant_id, key_of(row_id)) is not None
        for row_id in db.scalars(
            select(RatedUsageObligation.id).where(
                RatedUsageObligation.tenant_id == tenant_id,
                RatedUsageObligation.usage_reference.like(
                    f"{service_id}:{first.isoformat()}:%"
                ),
            )
        ).all()
    )


def is_settled() -> Any:
    """The rows of months that are settled. One from before the stamp is known
    by its state; one settled only because another system charges is not."""
    return or_(
        UsageMonth.settled_on.is_not(None),
        and_(
            UsageMonth.state.in_((MonthState.charged, MonthState.nothing)),
            UsageMonth.detail.is_(None),
        ),
    )


def settled_months(db: Session, tenant_id: UUID, service_id: UUID) -> set[date]:
    """The months already settled, at what was charged or at nothing. One settled
    only because another system charges is looked at again."""
    return set(
        db.scalars(
            select(UsageMonth.period_start).where(
                UsageMonth.tenant_id == tenant_id,
                UsageMonth.service_id == service_id,
                is_settled(),
            )
        )
    )


#: Why a month can't be worked out now, in words.
_CANT: Final = {
    "not_known": "not read",
    "no_price": "no price",
    "two_customers": "two customers",
    "part_month": "split month",
    "no_allowance": "no allowance",
}


def difference(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, settled: set[date]
) -> tuple[date, Decimal, Decimal | str] | None:
    """``(month, settled at, counted now)`` where an invoiced or settled month
    differs; counted as words where it can't be worked out, so that it stays
    shown. None: nothing to show."""
    if first not in settled and not billed(db, tenant_id, service_id, first):
        return None
    port = use_port()
    start = None if port is None else port.countable_from(db, tenant_id)
    if start is not None and first < start:
        return None  # closed by the rule from before the upgrade
    answer = worked(db, tenant_id, service_id, first, lock=False)
    rated = rated_for(db, tenant_id, service_id, first)[0]
    if isinstance(answer, str) and answer != "elsewhere":
        stands = settled_at(db, tenant_id, service_id, first, rated)
        return first, stands, _CANT.get(answer, answer)
    counted = Decimal(0) if isinstance(answer, str) else answer[2]
    if not differs(
        db,
        tenant_id=tenant_id,
        service_id=service_id,
        first=first,
        rated=rated,
        extra=counted,
    ):
        return None
    return first, settled_at(db, tenant_id, service_id, first, rated), counted


def differences(
    db: Session, tenant_id: UUID, service_id: UUID
) -> list[tuple[date, Decimal, Decimal | str]]:
    """Every invoiced or settled month that differs, however old."""
    settled = settled_months(db, tenant_id, service_id)
    found = {
        date.fromisoformat(said.split(":")[1])
        for said in db.scalars(
            select(RatedUsageObligation.usage_reference).where(
                RatedUsageObligation.tenant_id == tenant_id,
                RatedUsageObligation.usage_reference.like(f"{service_id}:%"),
            )
        )
    } | settled
    return [
        row
        for first in sorted(found)
        if (row := difference(db, tenant_id, service_id, first, settled))
    ]


def customer_of(
    db: Session, tenant_id: UUID, service_id: UUID, first: date
) -> UUID | None:
    """Whose allowance the month stood under."""
    return db.scalar(
        select(UsageAllowance.customer_id)
        .where(
            UsageAllowance.tenant_id == tenant_id,
            UsageAllowance.service_id == service_id,
            UsageAllowance.effective_from <= first,
        )
        .order_by(UsageAllowance.effective_from.desc())
        .limit(1)
    )


def behind(
    db: Session, tenant_id: UUID, service_id: UUID, first: date, zone: ZoneInfo
) -> bool:
    """Reports we hold and haven't counted yet may still belong to the month: a
    month settled now could never be charged higher."""
    port = use_port()
    if port is None:
        return False
    read = port.read_up_to(db, tenant_id)
    end = datetime.combine(month_of(first)[1] + timedelta(days=1), time(), tzinfo=zone)
    return (read is None or _aware(read) < end) and first not in settled_months(
        db, tenant_id, service_id
    )


def _elsewhere(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    first: date,
    now: datetime,
    said_by: str | None,
) -> PeriodAnswer:
    """A month another system charged. What was invoiced here all the same is a
    difference: a person credits it, nothing does by itself."""
    rated = rated_for(db, tenant_id, service_id, first)[0]
    if (
        not billed(db, tenant_id, service_id, first)
        or settled_at(db, tenant_id, service_id, first, rated) <= 0
    ):
        return PeriodAnswer("elsewhere")
    customer_id = customer_of(db, tenant_id, service_id, first)
    if said_by is None or customer_id is None:
        return PeriodAnswer("differs")
    lower = give_back(
        db,
        tenant_id=tenant_id,
        service_id=service_id,
        customer_id=customer_id,
        first=first,
        rated=rated,
        extra=Decimal(0),
        now=now,
        said_by=said_by,
    )
    return PeriodAnswer(lower.answer or "nothing")


def close_period(
    db: Session,
    *,
    scope: TenantScope,
    service_id: UUID,
    first: date,
    zone: ZoneInfo,
    now: datetime,
    grace_days: int,
    said_by: str | None = None,
) -> PeriodAnswer:
    """Work out one closed month of one service. Asking again changes nothing."""
    first, last = month_of(first)
    if not closed(last, now, zone, grace_days):
        raise Conflict("the period is not closed")
    tenant_id = scope.tenant_id
    answer = worked(db, tenant_id, service_id, first)
    if answer == "elsewhere":
        return _elsewhere(db, tenant_id, service_id, first, now, said_by)
    if isinstance(answer, str):
        return PeriodAnswer(answer)
    allowance, rule, extra = answer
    if behind(db, tenant_id, service_id, first, zone):
        return PeriodAnswer("behind")
    rated, count = rated_for(db, tenant_id, service_id, first)
    if (
        billed(db, tenant_id, service_id, first)
        or first in settled_months(db, tenant_id, service_id)
    ) and differs(
        db,
        tenant_id=tenant_id,
        service_id=service_id,
        first=first,
        rated=rated,
        extra=extra,
    ):
        # a run changes nothing of it; a person only gives back
        higher = extra > settled_at(db, tenant_id, service_id, first, rated)
        if said_by is None or higher:
            return PeriodAnswer("differs")
    lower = give_back(
        db,
        tenant_id=tenant_id,
        service_id=service_id,
        customer_id=allowance.customer_id,
        first=first,
        rated=rated,
        extra=extra,
        now=now,
        said_by=said_by,
    )
    if lower.answer is not None:
        return PeriodAnswer(lower.answer)
    already = lower.already
    if extra == already:
        return PeriodAnswer("nothing")
    row = rate_usage(
        db,
        scope=scope,
        command=RateUsage(
            usage_reference=reference(service_id, first, count + 1),
            service_reference=str(service_id),
            rule_id=rule.id,
            quantity=extra - already,
            usage_occurred_at=_priced_from(rule, first, zone),
            rated_at=now,
        ),
    )
    return PeriodAnswer("rated", row.id)


__all__ = [
    "AFTER_THEM",
    "DAYS_ALONE",
    "GIGABYTE",
    "Payer",
    "Payers",
    "PeriodAnswer",
    "UseCounted",
    "behind",
    "bind_payers",
    "bind_use",
    "charged_by_others",
    "charged_here_from",
    "close_period",
    "closed",
    "customer_of",
    "extra_gigabytes",
    "month_of",
    "rated_for",
    "reference",
]
