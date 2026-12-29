"""Change the plan of a subscription, at once or from the next period.

``plan_change`` says what it would do and saves nothing; ``change_plan`` does
it, once for one request. Who may ask and confirm is the caller's matter.

The new terms are a new version of the same contract line. Time already paid is
made even by one booking of the charge run: a charge prorated over the paid
period for a dearer plan, a credit of the unused days for a cheaper one, where
the old plan gives unused days back. A service billed after use needs none: the
run bills each version's days.

The new plan is taken at its published price. The line keeps its tax, and a
discount agreed for always while something is still left to charge; a discount
for a number of periods ends with the plan it was agreed for.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.actions import _registry, _timer
from dotmac_subscriptions.cadence import Interval, period_containing
from dotmac_subscriptions.charges import (
    SOURCE_KIND,
    SOURCE_SYSTEM,
    _asked,
    book_upgrade,
    counting_start,
    held_instead,
    line_state,
    paid_parts,
)
from dotmac_subscriptions.commands import (
    ContractLineInput,
    RecordSubscriptionContractVersionCommand,
)
from dotmac_subscriptions.engine import RatingInput, rate_recurring_line
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    begun_with,
    charge_key,
    charge_state,
    has_unpaid_invoices,
    lock_account,
    may_charge,
    still_charging,
)
from dotmac_subscriptions.next_hold import check_soon
from dotmac_subscriptions.rows import elsewhere, paid_ahead_row, said_row
from dotmac_subscriptions.service import (
    _cadence_from,
    _stored_utc,
    line_input,
    record_contract_version,
)
from dotmac_subscriptions.settings import (
    CHANGE_SAME_FAMILY,
    CHANGE_SAME_SOLD_TO,
    UPGRADE_LAPSE_DAYS,
    UPGRADE_LATE_PAYMENT_DAYS,
)
from dotmac_subscriptions.sold import _published_price
from dotmac_subscriptions.sold_in import refusal
from dotmac_subscriptions.speeds import gives_no_speed, lacks_speeds
from dotmac_subscriptions.statuses import ENDED, PriceSource, SoldTo
from dotmac_subscriptions.values import ExactAmount

PLAN_CHANGED_EVENT: Final = "subscriptions.subscription.plan_changed"
_ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class PlanChange:
    starts_at: datetime
    currency: str
    #: A period's price before VAT, now and after the change.
    old_price: Decimal
    new_price: Decimal
    #: Before VAT, for the days left of the paid period: more than zero is
    #: charged, less is credited. Zero: nothing is booked.
    due_now: Decimal
    #: It takes effect when the difference has been paid.
    waiting: bool = False


@dataclass(frozen=True, slots=True)
class _Planned:
    said: PlanChange
    contract: SubscriptionContract
    version: SubscriptionContractVersion
    line: SubscriptionContractLine
    plan: Offer
    offer_version: OfferVersion
    price: OfferVersionPrice
    discount: Decimal
    #: The paid period the difference falls in, and the charge that paid it.
    paid: tuple[datetime, datetime, int] | None
    #: Days a pause moved the paid time on; whether unused days come back.
    moved: int
    gives_back: bool
    #: What the difference is recorded against: what was paid for these days.
    against: Decimal
    #: Billed ahead, so it begins with the next period whatever was asked.
    next_only: bool


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _period_price(
    version: SubscriptionContractVersion,
    period: Interval,
    unit_price: ExactAmount,
    quantity: Decimal,
    discount: Decimal,
    offer_ref: str,
) -> Decimal:
    rated = rate_recurring_line(
        RatingInput(
            unit_price=unit_price,
            quantity=quantity,
            cadence=_cadence_from(version),
            period=period,
            coverage=period,
            rating_policy_version=version.rating_policy_version,
            offer_version_ref=offer_ref,
        )
    ).pre_tax_amount.amount
    gross = unit_price.amount * quantity
    cent = Decimal(1).scaleb(-unit_price.scale)
    return (rated * (gross - discount) / gross).quantize(cent, ROUND_HALF_UP)


def _carried(line: SubscriptionContractLine, unit: ExactAmount, on: date) -> Decimal:
    """A discount that always holds goes along, while it fits the new price; one
    said in percent is worked out again from it. One that ended before ``on``
    stays behind."""
    if line.discount_until is not None and line.discount_until < on:
        return _ZERO
    if line.discount_periods is None and line.discount_percent is not None:
        cent = Decimal(1).scaleb(-unit.scale)
        share = unit.amount * line.quantity * line.discount_percent / 100
        return share.quantize(cent, ROUND_HALF_UP)
    if (
        line.discount_periods is None
        and line.discount_amount <= unit.amount * line.quantity
    ):
        return line.discount_amount
    return _ZERO


OTHER_FAMILY: Final = "The plan is of another family."
HAS_AGREED_PRICE: Final = "You have an agreed price."
HAS_UNPAID: Final = "You have an amount to pay."


def _held_plan(db: Session, tenant_id: UUID, offer_version_id: UUID) -> Offer | None:
    return db.scalar(
        select(Offer)
        .join(OfferVersion, OfferVersion.offer_id == Offer.id)
        .where(Offer.tenant_id == tenant_id, OfferVersion.id == offer_version_id)
    )


def _limited(db: Session, tenant_id: UUID, spec: Any) -> bool:
    return bool(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id))


def _within_limits(
    db: Session, tenant_id: UUID, offer_version_id: UUID, plan: Offer
) -> None:
    """What nobody changes a plan to."""
    if plan.is_add_on:
        raise _refuse("An add-on is not a plan to change to.")
    newest = db.scalar(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.offer_id == plan.id,
            OfferVersion.state == "published",
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    )
    if newest is not None and lacks_speeds(db, tenant_id, plan, newest):
        raise _refuse("The plan says no speeds: publish a version with them.")
    held = _held_plan(db, tenant_id, offer_version_id)
    if (
        held is not None
        and SoldTo.any not in (held.sold_to, plan.sold_to)
        and held.sold_to != plan.sold_to
        and _limited(db, tenant_id, CHANGE_SAME_SOLD_TO)
    ):
        raise _refuse("That plan is sold to another kind of customer.")


def _leaves_family(
    db: Session, tenant_id: UUID, offer_version_id: UUID, plan: Offer
) -> bool:
    """A limit of the portal: staff may go on, with a reason."""
    held = _held_plan(db, tenant_id, offer_version_id)
    return (
        held is not None
        and held.family_id != plan.family_id
        and _limited(db, tenant_id, CHANGE_SAME_FAMILY)
    )


def leaves_family(
    db: Session, tenant_id: UUID, contract_id: UUID, plan_code: str
) -> bool:
    """Whether that plan is outside the family the subscription may stay in."""
    version_id = db.scalar(
        select(SubscriptionContractLine.offer_version_id)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
        .limit(1)
    )
    plan = db.scalar(
        select(Offer).where(Offer.tenant_id == tenant_id, Offer.code == plan_code)
    )
    if version_id is None or plan is None:
        return False
    return _leaves_family(db, tenant_id, version_id, plan)


def billed_ahead(timing: str, status: str, last: Any) -> bool:
    """Whether the running period is invoiced before it is used."""
    if timing != "advance" or (last is not None and last.period_index is None):
        return False
    return status != "waiting" or last is not None


def difference(
    paid_level: Decimal,
    current: Decimal,
    new: Decimal,
    *,
    left: int,
    whole: int,
    gives_back: bool,
    cent: Decimal,
) -> tuple[Decimal, Decimal]:
    """``(due before VAT, the price it is recorded against)`` for the days left
    of a paid period. A dearer plan is owed only above what was paid for these
    days; a cheaper one gives back only what was paid above it."""
    if new > current:
        against = max(paid_level, current)
        gap = max(new - against, _ZERO)
    elif new < current:
        against = max(min(paid_level, current), new)
        gap = new - against if gives_back else _ZERO
    else:
        return _ZERO, current
    if whole <= 0 or left <= 0:
        return _ZERO, against
    return (gap * left / whole).quantize(cent, ROUND_HALF_UP), against


def days_left(first: date, end: date, today: date, moved: int) -> tuple[int, int]:
    """``(days left, days of the period)``; days a pause moved on are left."""
    whole = (end - first).days
    return min(whole, (end - today).days + moved), whole


def _planned(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    plan_code: str,
    *,
    at_once: bool,
    now: datetime,
    may_leave_family: bool,
) -> _Planned:
    contract = db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    if contract is None:
        raise NotFoundError("Subscription not found")
    status = str(contract.status)
    if status not in ("waiting", "active"):
        raise _refuse(f"The plan can't be changed while it is {status}.")
    version = db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    if version is None:
        raise _refuse("There are no terms in force to change.")
    if _stored_utc(version.starts_at) > now:
        raise _refuse("A change is already waiting for its day.")
    lines = db.scalars(
        select(SubscriptionContractLine).where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version.id,
        )
    ).all()
    own = [held for held in lines if not held.add_on]
    if len(own) != 1:
        raise _refuse("Which of its prices to change can't be told.")
    line = held_instead(db, tenant_id, own[0])
    if db.scalar(
        select(SubscriptionPlanChange.id)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_line_key == line.contract_line_key,
            SubscriptionPlanChange.state == "waiting",
        )
        .limit(1)
    ):
        raise _refuse("An upgrade is waiting for its payment.")
    plan = db.scalar(
        select(Offer).where(Offer.tenant_id == tenant_id, Offer.code == plan_code)
    )
    if plan is None:
        raise NotFoundError("Plan not found")
    if plan.status != "published":
        raise _refuse("The plan is not on sale.")
    if str(plan.id) == line.product_link_ref:
        raise _refuse("It is on that plan already.")
    if said := refusal(db, tenant_id, plan.id, contract_id, contract.customer_id):
        raise _refuse(said)
    _within_limits(db, tenant_id, line.offer_version_id, plan)
    if not may_leave_family and _leaves_family(
        db, tenant_id, line.offer_version_id, plan
    ):
        raise _refuse(OTHER_FAMILY)
    found = _published_price(db, tenant_id, plan.id, line.currency)
    if found is None:
        raise _refuse(f"The plan has no single price on sale in {line.currency}.")
    offer_version, price = found
    unit = ExactAmount(price.amount, price.currency, price.scale)
    carried = _carried(line, unit, company_day(db, tenant_id, now))
    history: list[SubscriptionLineCharge] = _asked(
        db, tenant_id, line.contract_line_key
    )
    last = history[-1] if history else None
    _, period = period_containing(
        cadence=_cadence_from(version),
        contract_start=counting_start(contract, version),
        moment=now,
    )
    # invoiced before the days are used: a change inside them would charge twice
    ahead = last is not None and paid_ahead_row(db, tenant_id, contract, last)
    # a said day billed after use is nothing billed here
    counted = None if last is not None and said_row(last) and not ahead else last
    next_only = billed_ahead(version.collection_timing, status, counted)
    starts = (
        period.ends_at if next_only or not (at_once or status == "waiting") else now
    )
    paid = None
    moved = 0
    if ahead:
        # paid ahead: the paid time decides, not the calendar
        starts = now
        state = line_state(db, tenant_id, last)
        if state is not None and state.state in ("waiting", "needs_a_look"):
            raise _refuse("A payment for this service is waiting.")
        if state is not None and state.starts_at and state.ends_at:
            moved = last.moved_days
            if contract.count_rule == "works" and contract.started_on is None:
                # none of the paid days has run, however long the wait has been
                waited = company_day(db, tenant_id, now) - company_day(
                    db, tenant_id, state.starts_at
                )
                moved = max(moved, waited.days)
            until = state.ends_at + timedelta(days=moved)
            if until > now:
                if not said_row(last):  # a said day is no period
                    period = Interval(state.starts_at, state.ends_at)
                if not at_once:
                    starts = until
                elif not said_row(last):  # charged elsewhere: no difference
                    paid = (state.starts_at, state.ends_at, last.number)
    old = _period_price(
        version,
        period,
        ExactAmount(line.unit_price, line.currency, line.scale),
        line.quantity,
        line.discount_amount if last is None or last.discounted else _ZERO,
        f"{line.offer_version_id}:{line.offer_version}",
    )
    new = _period_price(
        version,
        period,
        unit,
        line.quantity,
        carried,
        f"{offer_version.id}:{offer_version.version}",
    )
    due, against = _ZERO, old
    gives_back = bool(
        db.scalar(
            select(Offer.downgrade_gives_back)
            .join(OfferVersion, OfferVersion.offer_id == Offer.id)
            .where(OfferVersion.id == line.offer_version_id)
        )
    )
    if paid is not None:
        assert last is not None
        if new > old:
            _say_uncredited(
                db, tenant_id, line.contract_line_key, last.number, paid[1], moved
            )
        # all that was paid for these days, whatever plan it is on now
        level = sum(
            (part.left for part in paid_parts(db, tenant_id, last, before=uuid4())),
            _ZERO,
        )
        first, end, today = (
            company_day(db, tenant_id, moment) for moment in (paid[0], paid[1], now)
        )
        left, whole = days_left(first, end, today, moved)
        due, against = difference(
            level,
            old,
            new,
            left=left,
            whole=whole,
            gives_back=gives_back,
            cent=Decimal(1).scaleb(-unit.scale),
        )
    return _Planned(
        PlanChange(starts, line.currency, old, new, due),
        contract,
        version,
        line,
        plan,
        offer_version,
        price,
        carried,
        paid,
        moved,
        gives_back,
        against,
        next_only,
    )


def plan_change(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    plan_code: str,
    *,
    at_once: bool,
    now: datetime,
) -> PlanChange:
    """What the change would do; nothing is saved."""
    return _planned(
        db,
        tenant_id,
        contract_id,
        plan_code,
        at_once=at_once,
        now=now,
        may_leave_family=True,
    ).said


def _idle_extras(
    db: Session, tenant_id: UUID, version_id: UUID, plan: OfferVersion
) -> list[str]:
    """The extras held that will give no speed above the new plan."""
    rows = db.execute(
        select(SubscriptionContractLine.description, OfferVersion)
        .join(
            OfferVersion,
            OfferVersion.id == SubscriptionContractLine.offer_version_id,
        )
        .where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version_id,
            SubscriptionContractLine.add_on.is_(True),
        )
    ).all()
    return [name for name, extra in rows if gives_no_speed(extra, plan)]


def planned_words(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    plan_code: str,
    *,
    at_once: bool,
    now: datetime,
    priced: Callable[..., str],
) -> tuple[str, datetime]:
    """The change in the words a change request shows, and its day. ``priced``
    says the prices; who asks for the request hands it over."""

    # who may leave the family is the asker's to judge: see leaves_family
    found = _planned(
        db,
        tenant_id,
        contract_id,
        plan_code,
        at_once=at_once,
        now=now,
        may_leave_family=True,
    )
    said = found.said
    period, today = None, now
    owes = found.paid is not None and (said.due_now != 0)
    if owes:
        first, end, day = (
            company_day(db, tenant_id, moment)
            for moment in (found.paid[0], found.paid[1], now)
        )
        # the days a pause moved on are still to come, up to the whole period
        day = max(first, day - timedelta(days=found.moved))
        period = (_midnight(first), _midnight(end))
        today = _midnight(day)
    words = priced(
        found.against if owes else said.old_price,
        said.new_price,
        said.currency,
        period=period,
        now=today,
        at_once=at_once and not found.next_only,
        unused_comes_back=found.gives_back,
    )
    idle = _idle_extras(db, tenant_id, found.version.id, found.offer_version)
    if found.paid is not None and said.due_now > 0:
        words = f"{words} The plan changes once the difference is paid."
    if found.next_only and at_once:
        day_it = company_day(db, tenant_id, said.starts_at)
        words = (
            f"{words} It is billed ahead, so the new plan begins on {day_it}, "
            "with the next period."
        )
        # agreed now: the terms are written ahead, before that period is billed
        return _with_idle(words, idle), now
    if not at_once:
        words = f"{words} From {company_day(db, tenant_id, said.starts_at)}."
    return _with_idle(words, idle), said.starts_at


def _with_idle(words: str, idle: list[str]) -> str:
    """The extras that will give nothing, named last and two at most: a request
    cuts its words short, and what has to be paid first is never what is cut."""
    if not idle:  # named; a person ends them, not the program
        return words
    named = ", ".join(idle[:2])
    if len(idle) > 2:
        named = f"{named} and {len(idle) - 2} more"
    return f"{words} No more speed from: {named}."


def person_needed(db: Session, tenant_id: UUID, contract_id: UUID, money: str) -> str:
    """An agreed price never moves by the customer's own press, and whoever
    has an invoice to pay is seen by a person: ``money`` "overdue", "any" or
    "never"."""
    found = db.execute(
        select(
            SubscriptionContract.billing_account_id,
            SubscriptionContractLine.price_source,
            SubscriptionContractLine.currency,
        )
        .join(
            SubscriptionContractVersion,
            (SubscriptionContractVersion.tenant_id == SubscriptionContract.tenant_id)
            & (SubscriptionContractVersion.contract_id == SubscriptionContract.id),
        )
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
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
            SubscriptionContractVersion.state == "effective",
            SubscriptionContractLine.add_on.is_(False),
        )
    ).all()
    if any(
        source in (PriceSource.agreed, PriceSource.carried_over)
        for _, source, _ in found
    ):
        return HAS_AGREED_PRICE
    if money != "never" and any(
        account is not None
        and has_unpaid_invoices(
            db, tenant_id, account, code, overdue_only=money == "overdue"
        )
        for account, _, code in found
    ):
        return HAS_UNPAID
    return ""


def next_day(
    db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
) -> datetime:
    """The day the next period begins: the end of the paid time, else of the
    calendar period; now when there are no terms."""
    version = db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    if version is None or _stored_utc(version.starts_at) > now:
        return now
    line = db.scalar(
        select(SubscriptionContractLine).where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version.id,
        )
    )
    history = [] if line is None else _asked(db, tenant_id, line.contract_line_key)
    if (
        history
        and history[-1].period_index is None
        and (
            not said_row(history[-1])
            or paid_ahead_row(
                db, tenant_id, db.get(SubscriptionContract, contract_id), history[-1]
            )
        )
    ):
        last = history[-1]
        state = line_state(db, tenant_id, last)
        if state is None or state.ends_at is None:
            return now
        return max(now, state.ends_at + timedelta(days=last.moved_days))
    _, period = period_containing(
        cadence=_cadence_from(version),
        contract_start=counting_start(
            db.get(SubscriptionContract, contract_id), version
        ),
        moment=now,
    )
    return period.ends_at


def _lapse_days(db: Session, tenant_id: UUID) -> object:
    return resolve_value(
        db, UPGRADE_LAPSE_DAYS.domain, UPGRADE_LAPSE_DAYS.key, tenant_id=tenant_id
    )


def _record_terms(
    db: Session,
    contract: SubscriptionContract,
    version: SubscriptionContractVersion,
    line: SubscriptionContractLine,
    plan: Offer,
    offer_version: OfferVersion,
    price: OfferVersionPrice,
    discount: Decimal,
    *,
    starts_at: datetime,
    request: str,
    actor: str,
    now: datetime,
) -> None:
    """The new plan's terms from ``starts_at``."""
    at_plan_price = offer_version.pricing_mode == "catalog_price"
    ends = version.declared_ends_at
    record_contract_version(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(contract.tenant_id),
            contract_id=contract.id,
            source_code=version.source_code,
            source_id=version.source_id,
            source_version=version.source_version + 1,
            starts_at=starts_at,
            ends_at=None if ends is None else _stored_utc(ends),
            currency=version.currency,
            cadence=_cadence_from(version),
            lines=(
                ContractLineInput(
                    contract_line_key=line.contract_line_key,
                    charge_model_code=price.charge_model_code,
                    source_code=line.source_code,
                    source_id=line.source_id,
                    source_version=line.source_version,
                    description=plan.name[:255],
                    product_link_ref=str(plan.id),
                    quantity=line.quantity,
                    unit_price=ExactAmount(price.amount, price.currency, price.scale),
                    offer_version_id=offer_version.id,
                    offer_version=offer_version.version,
                    price_key=price.price_key if at_plan_price else None,
                    price_source=(
                        PriceSource.plan_version
                        if at_plan_price
                        else PriceSource.agreed
                    ),
                    tax_category=line.tax_category,
                    price_includes_tax=line.price_includes_tax,
                    discount_amount=discount,
                    # the last day of what is carried stays its last day
                    discount_until=line.discount_until if discount else None,
                    discount_percent=line.discount_percent if discount else None,
                ),
                *(
                    line_input(held)
                    for held in _lines(db, contract.tenant_id, version.id)
                    if held.add_on
                ),
            ),
            actor=actor,
            reason="change of plan",
            recorded_at=now,
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=f"plan:{request}",
        ),
        registry=_registry(),
        timer=_timer(),
    )
    if contract.description == line.description:
        contract.description = plan.name[:255]
    check_soon(db, contract.tenant_id, contract.id)


def upgrades_to_settle(db: Session, tenant_id: UUID, now: datetime) -> list[UUID]:
    """Upgrades that wait, and stopped ones a payment may still reach."""
    return list(
        db.scalars(
            select(SubscriptionPlanChange.id)
            .where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                or_(
                    SubscriptionPlanChange.state == "waiting",
                    and_(
                        SubscriptionPlanChange.state == "lapsed",
                        SubscriptionPlanChange.closed.is_(False),
                    ),
                ),
            )
            .order_by(SubscriptionPlanChange.changed_at)
        )
    )


def settle_upgrade(ctx: ListContext, change_id: UUID) -> str:
    """Ask for the difference; apply the change once it is paid, or let it lapse.
    Answers where the change stands."""
    db, tenant_id = ctx.db, ctx.tenant_id
    # the contract first, then the change: the order every other road locks in
    contract = db.scalar(
        select(SubscriptionContract)
        .join(
            SubscriptionPlanChange,
            SubscriptionPlanChange.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionPlanChange.id == change_id,
        )
        .with_for_update(of=SubscriptionContract)
    )
    change = db.scalar(
        select(SubscriptionPlanChange)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.id == change_id,
        )
        .with_for_update()
    )
    if contract is None or change is None or change.state == "applied":
        return "applied"
    key = charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(change.id), "0")
    if change.state == "waiting" and contract.billing_account_id is not None:
        # money can't land between this look and a lapse
        lock_account(db, tenant_id, contract.billing_account_id)
    state = charge_state(db, tenant_id, key)
    # looked at first: an upgrade whose money can't be asked still lapses
    lapsed = change.lapses_at is not None and _stored_utc(change.lapses_at) <= ctx.now
    began = None
    if not lapsed and change.state == "waiting":
        began = begun_with(db, tenant_id)
    if (
        not lapsed
        and change.state == "waiting"
        and str(contract.status) not in ENDED
        # asking begins a charge: only while charging is on, for changes since
        and may_charge(db, tenant_id, company_day(db, tenant_id, change.changed_at))
    ):
        book_upgrade(ctx, change.id)  # waiting: always the dearer price
        still_charging(db, tenant_id, began)
        state = charge_state(db, tenant_id, key)
    if state is not None and state.state in ("paid", "invoiced"):
        # stopped too long ago: not applied by itself, a person sees it
        if change.state != "lapsed" or not _too_late(db, tenant_id, change, ctx.now):
            _apply(db, contract, change, ctx.actor_id, ctx.now)
    elif change.state == "lapsed":
        change.closed = state is None or state.state in ("withdrawn", "taken_back")
    elif change.state == "waiting" and (
        str(contract.status) in ENDED
        or lapsed
        or (state is not None and state.state in ("withdrawn", "taken_back"))
    ):
        change.state = "lapsed"
        change.booked = True
    db.flush()
    return change.state


def _too_late(
    db: Session, tenant_id: UUID, change: SubscriptionPlanChange, now: datetime
) -> bool:
    spec = UPGRADE_LATE_PAYMENT_DAYS
    days = resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)
    return _stored_utc(change.changed_at) <= now - timedelta(days=int(str(days)))


def paid_late(
    db: Session, tenant_id: UUID, now: datetime
) -> list[tuple[SubscriptionContract, SubscriptionPlanChange]]:
    """Stopped upgrades paid too late to apply: the money is on the upgrade's
    charge until a person credits it."""
    found = db.execute(
        select(SubscriptionContract, SubscriptionPlanChange)
        .join(
            SubscriptionPlanChange,
            SubscriptionPlanChange.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.state == "lapsed",
            SubscriptionPlanChange.closed.is_(False),
        )
        .order_by(SubscriptionPlanChange.changed_at)
    ).all()
    late = []
    for contract, change in found:
        if not _too_late(db, tenant_id, change, now):
            continue
        key = charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(change.id), "0")
        state = charge_state(db, tenant_id, key)
        if state is not None and state.state in ("paid", "invoiced"):
            late.append((contract, change))
    return late


def waiting_upgrade(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    return (
        db.scalar(
            select(SubscriptionPlanChange.id)
            .where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.contract_id == contract_id,
                SubscriptionPlanChange.state == "waiting",
            )
            .limit(1)
        )
        is not None
    )


def take_back(
    db: Session, tenant_id: UUID, contract_id: UUID, *, actor: str, why: str
) -> None:
    """A person takes a waiting upgrade back: nothing is asked for it any more,
    and another change can be made. One that is paid for stays."""
    account_id = db.scalar(
        select(SubscriptionContract.billing_account_id)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    change = db.scalar(
        select(SubscriptionPlanChange)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_id == contract_id,
            SubscriptionPlanChange.state == "waiting",
        )
        .with_for_update()
    )
    if change is None:
        raise _refuse("No upgrade is waiting.")
    if account_id is not None:
        lock_account(db, tenant_id, account_id)  # paid or not, decided once
    state = charge_state(
        db, tenant_id, charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(change.id), "0")
    )
    if state is not None and state.state in ("paid", "invoiced"):
        raise _refuse("The difference has been paid: the change is being made.")
    change.state = "lapsed"
    change.booked = True
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=actor,
        action=PLAN_CHANGED_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"taken_back": True, "why": why},
    )
    db.flush()


def move_written_ahead(
    db: Session,
    contract: SubscriptionContract,
    moved: dict[UUID, tuple[datetime, datetime]],
    *,
    now: datetime,
) -> None:
    """Terms written for the next paid period wait for the days a pause moved
    on. Terms are never edited: the old ones are written again up to the new end
    of the paid time, and the new ones again from there."""
    tenant_id = contract.tenant_id
    current = _effective(db, tenant_id, contract.id)
    if current is None or current.supersedes_id is None:
        return
    starts = _stored_utc(current.starts_at)
    lines = _lines(db, tenant_id, current.id)
    ends = [
        moved[line.contract_line_key][1]
        for line in lines
        if line.contract_line_key in moved
        and moved[line.contract_line_key][0]
        <= starts
        < moved[line.contract_line_key][1]
    ]
    if not ends:
        return
    until = max(ends)
    old = db.get(SubscriptionContractVersion, current.supersedes_id)
    first = max(now, starts + timedelta(seconds=1))
    if old is None or first >= until:
        return
    _write_again(db, current, old, first, request=f"pause:{current.id}:old", now=now)
    held = _effective(db, tenant_id, contract.id)
    declared = current.declared_ends_at
    if held is not None and (declared is None or _stored_utc(declared) > until):
        _write_again(
            db, held, current, until, request=f"pause:{current.id}:new", now=now
        )
    for change in db.scalars(
        select(SubscriptionPlanChange).where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_id == contract.id,
            SubscriptionPlanChange.starts_at == current.starts_at,
        )
    ):
        change.starts_at = until


def _effective(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> SubscriptionContractVersion | None:
    return db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    )


def _lines(
    db: Session, tenant_id: UUID, version_id: UUID
) -> list[SubscriptionContractLine]:
    return list(
        db.scalars(
            select(SubscriptionContractLine).where(
                SubscriptionContractLine.tenant_id == tenant_id,
                SubscriptionContractLine.contract_version_id == version_id,
            )
        )
    )


def _write_again(
    db: Session,
    current: SubscriptionContractVersion,
    terms: SubscriptionContractVersion,
    starts_at: datetime,
    *,
    request: str,
    now: datetime,
    lines: tuple[ContractLineInput, ...] | None = None,
    actor: str = "pause",
    reason: str = "paid days moved by a pause",
) -> None:
    """The lines and cadence of ``terms``, in force after ``current``."""
    declared = current.declared_ends_at
    record_contract_version(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(current.tenant_id),
            contract_id=current.contract_id,
            source_code=current.source_code,
            source_id=current.source_id,
            source_version=current.source_version + 1,
            starts_at=starts_at,
            ends_at=None if declared is None else _stored_utc(declared),
            currency=terms.currency,
            cadence=_cadence_from(terms),
            lines=lines
            or tuple(
                line_input(line) for line in _lines(db, current.tenant_id, terms.id)
            ),
            actor=actor,
            reason=reason,
            recorded_at=now,
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=request,
        ),
        registry=_registry(),
        timer=_timer(),
    )


def _say_uncredited(
    db: Session,
    tenant_id: UUID,
    line_key: UUID,
    number: int,
    ends: datetime,
    moved: int,
) -> None:
    """D-903: a cheaper plan is credited by the charge run. Until it is, the
    dearer price still counts as paid and going back up would ask nothing. It
    isn't credited here: the press doesn't carry the right to credit."""
    changed = db.scalar(
        select(SubscriptionPlanChange.changed_at)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_line_key == line_key,
            SubscriptionPlanChange.paid_number == number,
            SubscriptionPlanChange.booked.is_(False),
            SubscriptionPlanChange.new_price < SubscriptionPlanChange.old_price,
        )
        .limit(1)
    )
    if changed is None:
        return
    renews = company_day(db, tenant_id, ends + timedelta(days=moved))
    when = (
        "Try again after the next charge run, which is every hour"
        if may_charge(db, tenant_id, company_day(db, tenant_id, changed))
        else "The charge run does not book it: charging was not on then"
    )
    raise _refuse(
        "The credit for the last change of plan is not booked yet. "
        f"{when}. From {renews:%d %B %Y}, when the paid time ends, a dearer "
        "plan can be chosen in any case."
    )


def _apply(
    db: Session,
    contract: SubscriptionContract,
    change: SubscriptionPlanChange,
    actor: str,
    now: datetime,
) -> None:
    """The paid-for change, from now. A service that ended meanwhile keeps its
    terms: what was paid is given back with the rest of the period."""
    change.state = "applied"
    change.booked = True
    if str(contract.status) in ENDED:
        return
    version = db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == contract.tenant_id,
            SubscriptionContractVersion.contract_id == contract.id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    line = (
        None
        if version is None
        else db.scalar(
            select(SubscriptionContractLine).where(
                SubscriptionContractLine.tenant_id == contract.tenant_id,
                SubscriptionContractLine.contract_version_id == version.id,
                SubscriptionContractLine.contract_line_key == change.contract_line_key,
            )
        )
    )
    plan = db.get(Offer, change.plan_id)
    offer_version = db.get(OfferVersion, change.offer_version_id)
    price = db.scalar(
        select(OfferVersionPrice).where(
            OfferVersionPrice.tenant_id == contract.tenant_id,
            OfferVersionPrice.offer_version_id == change.offer_version_id,
            OfferVersionPrice.currency == change.currency,
        )
    )
    if version is None or line is None or plan is None or offer_version is None:
        raise _refuse("The paid change can't be applied: its terms are gone.")
    if price is None:
        raise _refuse("The paid change can't be applied: its price is gone.")
    unit = ExactAmount(price.amount, price.currency, price.scale)
    change.starts_at = now
    _record_terms(
        db,
        contract,
        version,
        line,
        plan,
        offer_version,
        price,
        _carried(line, unit, company_day(db, contract.tenant_id, now)),
        starts_at=now,
        request=change.request,
        actor=actor,
        now=now,
    )


def change_plan(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    plan_code: str,
    *,
    at_once: bool,
    request: str,
    actor: str,
    now: datetime,
    outside_family: str = "",
) -> PlanChange:
    """Change it in the caller's save. ``outside_family`` is the reason a person
    of the staff gave for leaving the plan's family. The same ``request`` again
    answers what was done and changes nothing."""
    done = db.scalar(
        select(SubscriptionPlanChange).where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.request == request,
        )
    )
    if done is not None:
        plan = db.get(Offer, done.plan_id)
        if (
            done.contract_id != contract_id
            or plan is None
            or plan.code != plan_code
            or done.at_once != at_once
        ):
            raise _refuse("This request was used for another change.")
        if done.state == "lapsed":
            raise _refuse("The difference was not paid in time: ask again.")
        return PlanChange(
            _stored_utc(done.starts_at),
            done.currency,
            done.old_price,
            done.new_price,
            done.due_now,
            done.state == "waiting",
        )
    planned = _planned(
        db,
        tenant_id,
        contract_id,
        plan_code,
        at_once=at_once,
        now=now,
        may_leave_family=bool(outside_family.strip()),
    )
    said, version, line = planned.said, planned.version, planned.line
    offer_version, price = planned.offer_version, planned.price
    if said.starts_at <= _stored_utc(version.starts_at):
        raise _refuse("The terms in force began at that moment or later.")
    # more money for time already paid: nothing changes until it is in
    # charged by another system: no money is asked or given back for the change
    money = not elsewhere(planned.contract)
    waits = money and planned.paid is not None and said.due_now > 0
    if not waits:
        _record_terms(
            db,
            planned.contract,
            version,
            line,
            planned.plan,
            offer_version,
            price,
            planned.discount,
            starts_at=said.starts_at,
            request=request,
            actor=actor,
            now=now,
        )
    books = money and said.due_now != 0 and planned.paid is not None
    paid = planned.paid if books else None
    db.add(
        SubscriptionPlanChange(
            tenant_id=tenant_id,
            contract_id=contract_id,
            contract_line_key=line.contract_line_key,
            request=request,
            plan_id=planned.plan.id,
            at_once=at_once,
            starts_at=said.starts_at,
            changed_at=now,
            currency=said.currency,
            old_price=said.old_price if paid is None else planned.against,
            new_price=said.new_price,
            due_now=said.due_now,
            period_starts_at=None if paid is None else paid[0],
            period_ends_at=None if paid is None else paid[1],
            paid_number=None if paid is None else paid[2],
            days_moved=0 if paid is None else planned.moved,
            state="waiting" if waits else "applied",
            offer_version_id=offer_version.id,
            lapses_at=(
                now + timedelta(days=int(str(_lapse_days(db, tenant_id))))
                if waits
                else None
            ),
            booked=paid is None,
        )
    )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=actor,
        action=PLAN_CHANGED_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={
            "from": line.description,
            "to": planned.plan.name,
            "starts_at": said.starts_at.isoformat(),
            "due_now": str(said.due_now),
            "waits_for_payment": waits,
            **({"outside_family": outside_family} if outside_family else {}),
        },
    )
    db.flush()
    return replace(said, waiting=waits)


__all__ = [
    "PLAN_CHANGED_EVENT",
    "PlanChange",
    "change_plan",
    "leaves_family",
    "move_written_ahead",
    "next_day",
    "plan_change",
    "planned_words",
    "settle_upgrade",
    "take_back",
    "upgrades_to_settle",
    "waiting_upgrade",
]
