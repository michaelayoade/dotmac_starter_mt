"""The charges of subscriptions, asked of money-flows.

Money-flows decides what a charge becomes. This module says what is charged and
when the next one is due: prepaid counts charges and is due where the paid
period ends, postpaid keeps calendar periods. Nothing here writes an invoice or
a payment, and money-flows never calls or locks a subscription but to read a
charge back.

A line is listed and never charged while it has no billing account or no VAT
category. The caller owns the transaction: one per account."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING, Money, currency
from dotmac_kernel.notice_road import full_days_since
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.cadence import (
    Interval,
    invoice_period,
)
from dotmac_subscriptions.engine import RatingInput, rate_recurring_line
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    Charge,
    ChargeKey,
    ask_for_charges,
    charge_state,
    charge_stopped,
    charged_here,
    charging_from,
    charging_since,
    covers_again,
    credit_unused,
    needs_period,
    prepaid_period_differs,
    refusals,
    refused,
    stops_apply,
    total_again,
)
from dotmac_subscriptions.money import (
    charge as new_charge,
)
from dotmac_subscriptions.money import (
    charge_key as new_charge_key,
)
from dotmac_subscriptions.next_hold import (
    release,
    take_paid_ahead,
    why_not_kept,
)
from dotmac_subscriptions.rows import (
    _BOUNCE_WARNING,
    _MAX_PERIODS,
    NOBODY_REACHED,
    PAID_DAYS_MOVED_EVENT,
    SETUP,
    SOURCE_KIND,
    SOURCE_SYSTEM,
    TERMS_AHEAD,
    _amount,
    _asked,
    _cannot_start,
    _chargeable,
    _charged_lines,
    _credited_newest,
    _ended_of,
    _first_total,
    _Free,
    _goes_on_from,
    _in_force,
    _kind,
    _leave_voided,
    _line,
    _never_came_in,
    _never_ran,
    _newest,
    _next_postpaid,
    _of,
    _pause_charged,
    _sale_line,
    _setting,
    _since,
    _unbooked,
    _used_part,
    _versions,
    _voided_unanswered,
    _waiting_to_be_asked,
    carried_now,
    company_midnight,
    counting_start,
    elsewhere,
    live_period,
    past_the_stop,
    said_row,
)
from dotmac_subscriptions.service import _cadence_from, _stored_utc
from dotmac_subscriptions.settings import (
    ADD_ON_AFTER_PAYMENT,
    INVOICE_WAITING,
    PAUSE_CHARGED,
    PAUSE_MOVES_PAID_DAYS,
    PREPAID_WARN_DAYS,
    SETUP_NEVER_RAN,
)
from dotmac_subscriptions.statuses import (
    ENDED,
    POSTPAID_CHARGED,
    PREPAID_CHARGED,
    STILL_ASKED,
    Cause,
    NotCharged,
)
from dotmac_subscriptions.values import ExactAmount


@dataclass(slots=True)
class AccountReport:
    asked: list[UUID] = field(default_factory=list)
    #: Lines whose last charge waits for money or for a person.
    waiting: list[UUID] = field(default_factory=list)
    #: Lines with a period older than the look-back: a person decides.
    too_old: list[UUID] = field(default_factory=list)
    #: Periods whose price was nothing.
    free: list[UUID] = field(default_factory=list)
    #: Lines that can't be charged: no VAT category.
    unpriced: list[UUID] = field(default_factory=list)
    #: What is asked, as it is asked: ``(service, charge)``.
    charges: list[tuple[UUID, Charge]] = field(default_factory=list)
    #: Lines whose new period is held back after a bounce, where asked to show it.
    held: list[UUID] = field(default_factory=list)
    #: Waiting services the charge makes active.
    activates: list[UUID] = field(default_factory=list)
    #: Lines with days after a handover that nobody charged: ask or leave them.
    unanswered: list[UUID] = field(default_factory=list)
    #: Of ``waiting``, in a final bill: the lines nothing else names, because
    #: no charge of theirs waits (credited and not answered, asked and lost).
    unbilled: list[UUID] = field(default_factory=list)


def _key(line_key: UUID, number: int, again: int = 0) -> ChargeKey:
    """``again``: how often the period was asked again after a void."""
    version = f"{number}.{again}" if again else str(number)
    return new_charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(line_key), version)


def _row_key(row: SubscriptionLineCharge) -> ChargeKey:
    return _key(row.contract_line_key, row.number, row.again)


def line_state(db: Session, tenant_id: UUID, row: SubscriptionLineCharge) -> Any:
    """Where the charge of this row stands; None if it was never taken."""
    if row.free and row.starts_at is not None and row.ends_at is not None:
        return _Free(_stored_utc(row.starts_at), _stored_utc(row.ends_at))
    if not charged_here():
        return None  # charged elsewhere: nothing here says where it stands
    return charge_state(db, tenant_id, _row_key(row))


def _charge(
    contract: SubscriptionContract,
    version: SubscriptionContractVersion,
    line: SubscriptionContractLine,
    asked: SubscriptionLineCharge,
    used_until: datetime | None = None,
) -> Charge | None:
    """The one way a charge is written out, so that what is asked and what is
    read back are equal."""
    if (
        contract.billing_account_id is None
        or not line.tax_category
        or line.price_includes_tax is None
    ):
        return None
    cadence = _cadence_from(version)
    period = invoice_period(
        cadence=cadence,
        contract_start=counting_start(contract, version),
        index=asked.period_index or 0,
    )
    part = None
    if asked.period_index is not None and asked.ends_at is not None:
        # Billed after use and only part of a period: up to where it ended (or
        # changed terms), or from where the time paid ahead stops.
        begins = max(period.starts_at, _stored_utc(asked.starts_at))
        ends = min(period.ends_at, _stored_utc(asked.ends_at))
        if (begins, ends) != (period.starts_at, period.ends_at):
            part = Interval(begins, ends)
    if used_until is not None:  # a period kept on unpaid, and ended inside it
        period = invoice_period(
            cadence=cadence, contract_start=_stored_utc(asked.starts_at), index=0
        )
        part = Interval(period.starts_at, used_until)
    rated = rate_recurring_line(
        RatingInput(
            unit_price=ExactAmount(line.unit_price, line.currency, line.scale),
            quantity=line.quantity,
            cadence=cadence,
            period=period,
            coverage=period if part is None else part,
            rating_policy_version=version.rating_policy_version,
            offer_version_ref=f"{line.offer_version_id}:{line.offer_version}",
        )
    ).pre_tax_amount
    if asked.discounted and line.discount_amount:
        # the same share off a part of a period as off a whole one
        gross = line.unit_price * line.quantity
        amount = rated.amount * (gross - line.discount_amount) / gross
        quantum = Decimal(1).scaleb(-line.scale)
        price = amount.quantize(quantum, rounding=ROUND_HALF_UP)
    else:
        price = rated.amount
    off = rated.amount - price
    # kept on the row when it is made; a kept row is never written again
    if off and getattr(asked, "id", None) is None:
        asked.discount_used = off
    agreed = getattr(asked, "agreed_price", None)
    if agreed is not None and asked.period_index is None and price > agreed:
        # paid ahead at a lower price; the difference is no discount
        price, off = agreed, Decimal(0)
    starts = None if asked.starts_at is None else _stored_utc(asked.starts_at)
    until = None if asked.ends_at is None else _stored_utc(asked.ends_at)
    return new_charge(
        key=_row_key(asked),
        billing_account_id=contract.billing_account_id,
        kind=(
            "used_days" if part is not None else "add_on" if line.add_on else "service"
        ),
        description=(
            f"{line.description[:200]} (less {rated.currency} {off:f} discount)"
            if off
            else line.description
        ),
        price=Money.of(price, currency(rated.currency)),
        price_includes_tax=line.price_includes_tax,
        tax_category=line.tax_category,
        due_at=_stored_utc(asked.due_at),
        starts_at=starts,
        ends_at=used_until or until,
        # prepaid with its dates: kept on unpaid, the period stays where it fell
        period_fixed=asked.period_index is None and asked.starts_at is not None,
        # Only a prepaid service is off while its charge waits, and never for
        # something on top of it.
        service_ref=str(contract.id) if starts is None and not line.add_on else None,
        contract_line_ref=str(asked.contract_line_key),
        contract_version=str(version.version),
        price_version_id=str(line.offer_version_id),
        # a later period is paid from the account's free money
        sale_line=(
            _sale_line(contract) if asked.number == 1 and not line.add_on else None
        ),
    )


def _discounted(
    db: Session,
    tenant_id: UUID,
    line: SubscriptionContractLine,
    history: list[SubscriptionLineCharge],
    day: date,
) -> bool:
    """Whether a period beginning on ``day`` still takes the agreed discount.
    A charge that was withdrawn does not count against the number of periods."""
    if not line.discount_amount:
        return False
    if line.discount_until is not None and day > line.discount_until:
        return False
    if line.discount_periods is None:
        return True
    used = 0
    for index, past in enumerate(history):
        # said again is a correction: only the last of said rows together counts
        if said_row(past) and (
            index + 1 == len(history) or not said_row(history[index + 1])
        ):
            used += past.elsewhere_periods
        if past.discounted:
            state = line_state(db, tenant_id, past)
            used += state is None or state.state != "withdrawn"
    return used < line.discount_periods


def move_paid_days(
    db: Session,
    contract: SubscriptionContract,
    since: date,
    now: datetime,
    *,
    own: bool,
) -> dict[UUID, tuple[datetime, datetime]]:
    """What was paid ahead when a pause began is owed after it: each line's
    paid time moves on by the days paused. No money moves. The caller empties
    ``paused_on``, so a pause is counted once. Answers, for each line moved, where
    its paid time ended before and ends now."""
    tenant_id = contract.tenant_id
    ends_moved: dict[UUID, tuple[datetime, datetime]] = {}
    if not _setting(db, tenant_id, PAUSE_MOVES_PAID_DAYS):
        return ends_moved
    if own and _setting(db, tenant_id, PAUSE_CHARGED):
        return ends_moved  # the paused days were charged
    days = (company_day(db, tenant_id, now) - since).days
    if days <= 0:
        return ends_moved
    line_keys = db.scalars(
        select(SubscriptionLineCharge.contract_line_key)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
        )
        .distinct()
    ).all()
    moved: dict[str, str] = {}
    for line_key in line_keys:
        history = _asked(db, tenant_id, line_key)
        last = history[-1]
        if last.period_index is not None:
            continue  # billed after use: nothing is paid ahead
        state = line_state(db, tenant_id, last)
        if state is None or state.ends_at is None:
            continue
        ends = state.ends_at + timedelta(days=last.moved_days)
        # a pause already in a said day counts only from the handover
        counted = getattr(last, "pause_from", None)
        from_day = since if counted is None else max(since, counted)
        line_days = days - (from_day - since).days
        if line_days <= 0 or company_day(db, tenant_id, ends) <= from_day:
            continue
        last.moved_days += line_days
        paid_until = ends + timedelta(days=line_days)
        ends_moved[line_key] = (ends, paid_until)
        moved[str(line_key)] = company_day(db, tenant_id, paid_until).isoformat()
        for change in db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.contract_line_key == line_key,
                SubscriptionPlanChange.state == "waiting",
            )
        ):
            change.days_moved += line_days  # an unpaid difference follows the time
    if moved:
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            action=PAID_DAYS_MOVED_EVENT,
            entity_type="subscription",
            entity_id=str(contract.id),
            details={"days": days, "paid_until": moved},
        )
    return ends_moved


def change_charge(db: Session, change: SubscriptionPlanChange) -> Charge | None:
    """The difference for a change to a dearer plan: the difference of a whole
    period, prorated by money-flows over the paid period it falls in. Written
    from the change and the terms it was asked under, so it reads the same
    while it waits and after it applies."""
    contract = db.get(SubscriptionContract, change.contract_id)
    if (
        change.state == "lapsed"
        or contract is None
        or contract.billing_account_id is None
        or (change.state == "waiting" and str(contract.status) in ENDED)
    ):
        return None
    version = _in_force(
        _versions(db, change.tenant_id, change.contract_id),
        _stored_utc(change.changed_at),
    )
    line = (
        None
        if version is None
        else _line(db, change.tenant_id, version.id, change.contract_line_key)
    )
    plan = db.get(Offer, change.plan_id)
    if (
        version is None
        or line is None
        or plan is None
        or not line.tax_category
        or line.price_includes_tax is None
        or change.period_starts_at is None
        or change.period_ends_at is None
        or change.new_price <= change.old_price
    ):
        return None
    quantum = Decimal(1).scaleb(-line.scale)
    return new_charge(
        key=_key(change.id, 0),
        billing_account_id=contract.billing_account_id,
        kind="service",
        description=plan.name[:255],
        price=Money.of(
            (change.new_price - change.old_price).quantize(
                quantum, rounding=DEFAULT_ROUNDING
            ),
            currency(change.currency),
        ),
        price_includes_tax=line.price_includes_tax,
        tax_category=line.tax_category,
        due_at=_stored_utc(change.changed_at),
        starts_at=_stored_utc(change.period_starts_at),
        ends_at=_stored_utc(change.period_ends_at),
        days_moved=change.days_moved,
        service_ref=None,
        contract_line_ref=str(change.contract_line_key),
        contract_version=str(version.version),
        price_version_id=str(change.offer_version_id),
    )


@dataclass(slots=True)
class _Part:
    """One invoice of a paid period: the original, or a difference."""

    key: ChargeKey
    rate: Decimal  # the price per period it stands for
    left: Decimal  # of that, what no earlier change gave back
    moved: int  # moved days already in its own period
    #: A plan difference: what its invoice asked; ``rate`` is less what went back.
    full: Decimal | None = None


def _price_of(db: Session, tenant_id: UUID, row: SubscriptionLineCharge) -> Decimal:
    """What one asked period was priced at, whatever has happened since."""
    contract = db.get(SubscriptionContract, row.contract_id)
    version = next(
        (
            v
            for v in _versions(db, tenant_id, row.contract_id)
            if v.id == row.contract_version_id
        ),
        None,
    )
    if contract is None or version is None:
        raise refused("paid_period_not_found")
    line = _line(db, tenant_id, version.id, row.contract_line_key)
    charge = None if line is None else _charge(contract, version, line, row)
    if charge is None:
        raise refused("paid_period_not_found")
    return charge.price.amount


def _take(parts: list[_Part], amount: Decimal) -> list[tuple[_Part, Decimal]]:
    """A smaller price comes off the newest invoices first."""
    taken = []
    for part in reversed(parts):
        share = min(part.left, amount)
        if share > 0:
            part.left -= share
            amount -= share
            taken.append((part, share))
    return taken


def _live_rates(
    db: Session, tenant_id: UUID, change: Any, difference: Decimal
) -> list[Decimal]:
    """Per version of a plan difference, the price of a whole period that its
    invoice still stands for. Each invoice is counted from its own total, never
    from what was asked again after it."""
    spans = change.asked_spans or []
    entries = list(change.asked_again or [])
    rates = [Decimal(span[0]) for span in spans]
    states = [
        charge_state(db, tenant_id, _key(change.id, 0, n))
        for n in range(len(rates) + 1)
    ]
    if not rates and states[0] is None:
        return [difference]
    base = change_charge(db, change)
    taxed = base is None or base.price_includes_tax
    cents = Decimal(1).scaleb(int(difference.as_tuple().exponent))
    live = []
    for n, state in enumerate(states):
        rate = difference if n == 0 else rates[n - 1]
        part = getattr(state, "went_back" if taxed else "went_back_pre_tax", None)
        if getattr(state, "state", None) == "withdrawn":
            rate = Decimal(0)  # nothing of this invoice stands
        elif part is not None and part.amount > 0:
            total = (
                _first_total(db, tenant_id, change, state, difference)
                if n == 0
                else _amount(entries[n - 1])
            )
            left = max(total - part.amount, Decimal(0))
            rate = rate * left / total if total > 0 else Decimal(0)
        live.append(rate.quantize(cents, ROUND_HALF_UP))
    return live


def paid_parts(
    db: Session,
    tenant_id: UUID,
    row: SubscriptionLineCharge,
    before: UUID | None = None,
) -> list[_Part]:
    """Everything paid for the period of ``row``, less what changes of plan gave
    back; up to the change ``before``."""
    changes = db.scalars(
        select(SubscriptionPlanChange)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_line_key == row.contract_line_key,
            SubscriptionPlanChange.paid_number == row.number,
        )
        .order_by(SubscriptionPlanChange.changed_at)
    ).all()
    # the price matters only where a smaller one has to be taken off it
    if row.free:
        price = Decimal(0)
    elif before is None and not any(change.credited for change in changes):
        price = Decimal(1)
    else:
        price = _price_of(db, tenant_id, row)
    parts = [_Part(_row_key(row), price, price, 0)]
    for change in changes:
        if change.id == before:
            break
        if change.state == "lapsed":
            continue
        difference = change.new_price - change.old_price
        if difference > 0:
            spans = change.asked_spans or []
            asked = [Decimal(span[0]) for span in spans]
            # the first invoice still stands at the whole difference
            fulls = [difference, *asked]
            for n, rate in enumerate(_live_rates(db, tenant_id, change, difference)):
                if rate > 0:
                    parts.append(
                        _Part(
                            _key(change.id, 0, n),
                            rate,
                            rate,
                            change.days_moved,
                            full=fulls[n],
                        )
                    )
        elif change.credited:
            _take(parts, -difference)
    return parts


def give_back(
    ctx: ListContext,
    part: _Part,
    amount: Decimal,
    used_until: datetime,
    reason: str,
    *,
    moved: int,
    ref: str = "unused",
) -> bool:
    """Credit ``amount`` of one invoice's price for the days after
    ``used_until``; ``moved`` is what pauses have moved the paid time on."""
    if amount <= 0:
        return False
    note = credit_unused(
        ctx,
        part.key,
        used_until,
        reason,
        days_moved=max(0, moved - part.moved),
        share=min(Decimal(1), amount / (part.full or part.rate)),
        ref=ref,
        of_original=part.full is not None,
    )
    return note is not None


def book_upgrade(ctx: ListContext, change_id: UUID) -> None:
    """Ask for the difference of a change to a dearer price, once."""
    change = _unbooked(ctx, change_id)
    if change is None or change.new_price <= change.old_price:
        return
    charge = change_charge(ctx.db, change)
    if charge is None:
        raise refused("plan_change_not_chargeable")
    ask_for_charges(ctx, [charge], Key("job", f"plan:{change.id}"))
    change.booked = True


def book_change(ctx: ListContext, change_id: UUID) -> None:
    """One booking for one change: a charge for more, a credit for less."""
    change = _unbooked(ctx, change_id)
    if change is None:
        return
    if change.new_price > change.old_price:
        book_upgrade(ctx, change_id)
    else:
        row = ctx.db.scalar(
            select(SubscriptionLineCharge).where(
                SubscriptionLineCharge.tenant_id == ctx.tenant_id,
                SubscriptionLineCharge.contract_line_key == change.contract_line_key,
                SubscriptionLineCharge.number == change.paid_number,
            )
        )
        if row is None:
            raise refused("plan_change_not_creditable")
        parts = paid_parts(ctx.db, ctx.tenant_id, row, before=change.id)
        given = [
            give_back(
                ctx,
                part,
                share,
                _stored_utc(change.changed_at),
                "change of plan",
                moved=max(row.moved_days, change.days_moved),
                ref=f"plan:{change.id}",
            )
            for part, share in _take(parts, change.old_price - change.new_price)
        ]
        change.credited = any(given)
        change.booked = True


def _setup_charge(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    asked: tuple[datetime, bool] | None = None,
) -> Charge | None:
    """The one-time price, under the sale's own line and VAT; no discount."""
    versions = _versions(db, tenant_id, contract.id)
    if (
        not versions
        or contract.billing_account_id is None
        or not contract.setup_price
        or (asked is None and contract.setup_due is None)
    ):
        return None
    version = versions[0]
    line = db.scalars(
        select(SubscriptionContractLine)
        .where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version.id,
            SubscriptionContractLine.add_on.is_(False),
        )
        .order_by(SubscriptionContractLine.contract_line_key)
        .limit(1)
    ).one_or_none()
    if line is None or not line.tax_category or line.price_includes_tax is None:
        return None
    # a preview says when it would be asked; nothing is kept on the contract
    if asked is None:
        assert contract.setup_due is not None
        asked = contract.setup_due, bool(contract.setup_dated)
    due, dated = _stored_utc(asked[0]), asked[1]
    own = db.scalar(
        select(OfferVersion.tax_category).where(
            OfferVersion.tenant_id == tenant_id,
            OfferVersion.id == line.offer_version_id,
        )
    )
    quantum = Decimal(1).scaleb(-line.scale)
    return new_charge(
        key=_setup_key(contract.id),
        billing_account_id=contract.billing_account_id,
        kind="one_off",
        description=f"One-time: {line.description}"[:255],
        price=Money.of(
            contract.setup_price.quantize(quantum, rounding=DEFAULT_ROUNDING),
            currency(version.currency),
        ),
        price_includes_tax=line.price_includes_tax,
        tax_category=own or line.tax_category,
        due_at=due,
        # billed after use says its dates: the day it is asked
        starts_at=due if dated else None,
        ends_at=due + timedelta(days=1) if dated else None,
        period_fixed=dated,
        service_ref=None,
        contract_line_ref=str(line.contract_line_key),
        contract_version=str(version.version),
        price_version_id=str(line.offer_version_id),
        sale_line=_sale_line(contract),
    )


def _setup_key(contract_id: UUID, again: int = 0) -> ChargeKey:
    version = f"{SETUP}.{again}" if again else SETUP
    return new_charge_key(SOURCE_SYSTEM, SOURCE_KIND, str(contract_id), version)


def setup_keys(contract: Any) -> list[ChargeKey]:
    """The one-time price's charge and each time it was asked once more."""
    again = len(contract.setup_asked_again or [])
    return [_setup_key(contract.id, n) for n in range(again + 1)]


def _version_of(
    charge: Charge,
    amounts: list[str],
    n: int,
    spans: list[list[str]] | None = None,
) -> Charge | None:
    """Version ``n`` of a one-time price or plan difference. After the first it
    is the amount that was asked once more, and stands beside the others: the
    parts add up. ``spans`` (per version: rate, from, until) keeps the days a
    difference was for."""
    if not n:
        return None if amounts else charge
    if n > len(amounts):
        return None
    starts, ends = charge.starts_at, charge.ends_at
    if spans:
        starts = datetime.fromisoformat(spans[n - 1][1])
        ends = datetime.fromisoformat(spans[n - 1][2])
    return replace(
        charge,
        key=replace(
            charge.key, source_fact_version=f"{charge.key.source_fact_version}.{n}"
        ),
        price=Money.of(_amount(amounts[n - 1]), charge.price.currency),
        starts_at=starts,
        ends_at=ends,
        period_fixed=starts is not None,
        days_moved=0,
    )


def _owed_again(
    db: Session,
    tenant_id: UUID,
    charge: Charge,
    amounts: list[str],
) -> Decimal:
    """What never came in of any version and isn't asked once more yet."""
    gone = sum(
        (_went_back(db, tenant_id, charge, n) for n in range(len(amounts) + 1)),
        Decimal(0),
    )
    asked = [a for a in amounts if not a.startswith("v")]
    return gone - sum((_amount(a) for a in asked), Decimal(0))


def _version_key(charge: Charge, n: int) -> ChargeKey:
    version = str(charge.key.source_fact_version)
    return replace(charge.key, source_fact_version=f"{version}.{n}" if n else version)


def _went_back(db: Session, tenant_id: UUID, charge: Charge, n: int) -> Decimal:
    """What never came in of one version, in the terms of its price."""
    part = getattr(
        charge_state(db, tenant_id, _version_key(charge, n)),
        "went_back" if charge.price_includes_tax else "went_back_pre_tax",
        None,
    )
    return Decimal(0) if part is None else part.amount


def _cut_span(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    change: SubscriptionPlanChange,
) -> tuple[datetime, datetime, datetime]:
    """(the difference's own first day, its end, the day up to which it is still
    asked): cut where the period under it bounced or the service ended."""
    first = charge_state(db, tenant_id, _key(change.id, 0))
    starts = getattr(first, "starts_at", None) or change.period_starts_at
    assert starts is not None and change.period_ends_at is not None
    starts, ends = _stored_utc(starts), _stored_utc(change.period_ends_at)
    cut = _cut_to(db, tenant_id, contract, change, ends)
    return starts, ends, max(cut, starts)


def _cut_to(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    change: SubscriptionPlanChange,
    ends: datetime,
) -> datetime:
    """The day up to which a difference ending on ``ends`` is still asked: the
    service's end, or where the period under it bounced."""
    cut = ends
    if str(contract.status) in ENDED and contract.ended_on is not None:
        cut = min(cut, company_midnight(db, tenant_id, contract.ended_on))
    under = next(
        (
            row
            for row in _asked(db, tenant_id, change.contract_line_key)
            if row.number == change.paid_number
        ),
        None,
    )
    state = None if under is None else line_state(db, tenant_id, under)
    if (
        under is not None
        and getattr(state, "bounced_at", None) is not None
        and getattr(state, "ends_at", None) is not None
    ):
        cut = min(cut, _goes_on_from(state, under.moved_days))
    return cut


def _part_asked(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    change: SubscriptionPlanChange,
    base: Charge,
    amounts: list[str],
) -> tuple[Decimal, list[str] | None]:
    """What of a plan difference is owed again now, and its span: the part that
    went back, for the days up to the cut; (rate of a whole period, from, until)."""
    asked = [a for a in amounts if not a.startswith("v")]
    already = sum((_amount(a) for a in asked), Decimal(0))
    # only the first invoice's part is cut: a later version's is already cut
    first = _went_back(db, tenant_id, base, 0)
    later = sum(
        (_went_back(db, tenant_id, base, n) for n in range(1, len(amounts) + 1)),
        Decimal(0),
    )
    if first + later <= already:
        return Decimal(0), None
    starts, ends, cut = _cut_span(db, tenant_id, contract, change)

    def days(a: datetime, b: datetime) -> int:
        return (company_day(db, tenant_id, b) - company_day(db, tenant_id, a)).days

    whole, used = days(starts, ends), days(starts, cut)
    if whole <= 0 or used <= 0:
        return Decimal(0), None
    quantum = Decimal(1).scaleb(-base.price.currency.minor_units)
    owed = (first * used / whole).quantize(quantum, ROUND_HALF_UP) + later - already
    if owed <= 0:
        return Decimal(0), None
    assert change.period_starts_at is not None
    period = days(_stored_utc(change.period_starts_at), ends)
    rate = (owed * period / used).quantize(quantum, ROUND_HALF_UP)
    return owed, [str(rate), starts.isoformat(), cut.isoformat()]


def _unclear(
    db: Session, tenant_id: UUID, charge: Charge, amounts: list[str]
) -> Decimal:
    """The most that went back from an invoice of any version whose part for it
    can't be known."""
    most = Decimal(0)
    version = str(charge.key.source_fact_version)
    for n in range(len(amounts) + 1):
        state = charge_state(
            db,
            tenant_id,
            replace(charge.key, source_fact_version=f"{version}.{n}" if n else version),
        )
        unknown = getattr(state, "went_back_unclear", None)
        if unknown is not None:
            most = max(most, unknown.amount)
    return most


def _unclear_words(
    db: Session, tenant_id: UUID, charge: Charge, amounts: list[str]
) -> str:
    """The invoice, what went back and the other credit note, as billing says."""
    said = (
        getattr(
            charge_state(db, tenant_id, _version_key(charge, n)),
            "went_back_words",
            "",
        )
        for n in range(len(amounts) + 1)
    )
    return "; ".join(dict.fromkeys(word for word in said if word))[:400]


def _came_back(
    db: Session,
    tenant_id: UUID,
    billing_account_id: UUID,
    report: AccountReport,
    saving: bool,
) -> list[Charge]:
    """One-time prices and plan differences whose money never came in, asked
    once more for that part. A person's credit note adds nothing to it."""
    changed = select(SubscriptionPlanChange.contract_id).where(
        SubscriptionPlanChange.tenant_id == tenant_id,
        SubscriptionPlanChange.state == "applied",
        SubscriptionPlanChange.new_price > SubscriptionPlanChange.old_price,
    )
    query = (
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id == billing_account_id,
            SubscriptionContract.charged_elsewhere.is_(False),
            SubscriptionContract.nothing_more_at.is_(None),
            or_(
                SubscriptionContract.setup_due.is_not(None),
                SubscriptionContract.id.in_(changed),
            ),
        )
        .order_by(SubscriptionContract.id)
    )
    found: list[Charge] = []
    for contract in db.scalars(query.with_for_update() if saving else query).all():
        if contract.held_for_payment:
            continue
        sources: list[tuple[Any, str, Charge | None]] = []
        if not (str(contract.status) in ENDED and _never_ran(contract)):
            sources.append(
                (contract, "setup_asked_again", _setup_charge(db, tenant_id, contract))
            )
        for change in db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.contract_id == contract.id,
                SubscriptionPlanChange.state == "applied",
                SubscriptionPlanChange.new_price > SubscriptionPlanChange.old_price,
                SubscriptionPlanChange.closed.is_(False),
            )
        ):
            if not past_the_stop(db, tenant_id, change, datetime.now(UTC)):
                sources.append((change, "asked_again", change_charge(db, change)))
        for holder, column, base in sources:
            if base is None:
                continue
            amounts = list(getattr(holder, column) or [])
            unknown = _unclear(db, tenant_id, base, amounts)
            told = dict(contract.bounce_told or {})
            if saving and unknown > Decimal(told.get(str(holder.id), "0")):
                # never left out in silence: it waits for a person
                told[str(holder.id)] = str(unknown)
                contract.bounce_told = told
                contract.bounce_words = _unclear_words(db, tenant_id, base, amounts)
                contract.bounce_waits_since = datetime.now(UTC)
            # listed and never asked: a voided one-time price said to be asked
            for n in range(1, len(amounts) + 1):
                key = _version_key(base, n)
                if charge_state(db, tenant_id, key) is not None:
                    continue
                if (again := read_charge(db, tenant_id, key)) is not None:
                    found.append(again)
                    report.asked.append(UUID(str(again.contract_line_ref)))
                    report.charges.append((contract.id, again))
            span = None
            if column == "asked_again":
                owed, span = _part_asked(db, tenant_id, contract, holder, base, amounts)
            else:
                owed = _owed_again(db, tenant_id, base, amounts)
            if owed <= 0:
                continue
            amounts.append(str(owed))
            spans = None
            if span is not None:
                spans = [*(holder.asked_spans or []), span]
            charge = _version_of(base, amounts, len(amounts), spans)
            assert charge is not None
            if saving:
                # by name: what may be written here is these two columns
                if column == "asked_again":
                    holder.asked_again = amounts
                else:
                    holder.setup_asked_again = amounts
                if spans is not None:
                    holder.asked_spans = spans
            found.append(charge)
            report.asked.append(UUID(str(charge.contract_line_ref)))
            report.charges.append((contract.id, charge))
    return found


def contract_of(db: Session, tenant_id: UUID, key: ChargeKey) -> UUID | None:
    """The service a charge of ours is of; None: not ours, or not known."""
    if key.source_system != SOURCE_SYSTEM:
        return None
    ident = UUID(key.source_fact_id)
    kind = _kind(key.source_fact_version)
    if kind == SETUP:
        return ident
    if kind == "0":
        change = db.get(SubscriptionPlanChange, ident)
        return None if change is None else change.contract_id
    return db.scalars(
        select(SubscriptionLineCharge.contract_id)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == ident,
        )
        .limit(1)
    ).first()


def _used_only(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    change: Any,
    charge: Charge,
    n: int,
) -> Charge | None:
    """A plan difference that still waits, when the service ended or the period
    under it bounced: only the days up to then. None: none of them."""
    if charge.ends_at is None:
        return charge
    assert charge.starts_at is not None
    starts, ends = _stored_utc(charge.starts_at), _stored_utc(charge.ends_at)
    of = (starts, ends)  # the days the price is for
    if not n:  # the price of a whole period: used from the change on
        starts = max(starts, _stored_utc(change.changed_at))
    cut = min(ends, _cut_to(db, tenant_id, contract, change, ends))
    if cut >= ends:
        return charge

    def days(a: datetime, b: datetime) -> int:
        return (company_day(db, tenant_id, b) - company_day(db, tenant_id, a)).days

    used, whole = days(starts, cut), days(*of)
    if used <= 0 or whole <= 0:
        return None
    quantum = Decimal(1).scaleb(-charge.price.currency.minor_units)
    amount = (charge.price.amount * used / whole).quantize(quantum, ROUND_HALF_UP)
    if amount <= 0:
        return None
    return replace(
        charge,
        price=Money.of(amount, charge.price.currency),
        starts_at=starts,
        ends_at=cut,
        period_fixed=True,
        days_moved=0,
    )


def unpaid_once(db: Session, tenant_id: UUID, contract_id: UUID) -> Any:
    """The service, where a one-time price or plan difference asked once more is
    not paid and nobody has said what becomes of it at the end."""
    contract = db.scalar(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
    )
    if contract is None or contract.once_stop is not None:
        return None
    keys = setup_keys(contract)[1:]
    for change in db.scalars(
        select(SubscriptionPlanChange).where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_id == contract_id,
        )
    ):
        keys += [
            _key(change.id, 0, n) for n in range(1, len(change.asked_again or []) + 1)
        ]
    for key in keys:
        state = charge_state(db, tenant_id, key)
        if state is None or state.state in ("waiting", "needs_a_look"):
            return contract
    return None


def read_charge(db: Session, tenant_id: UUID, key: ChargeKey) -> Charge | None:
    """The charge as it is now; None: no longer asked."""
    if key.source_system != SOURCE_SYSTEM:
        return None
    head, _, more = key.source_fact_version.partition(".")
    if head == "0":
        change = db.get(SubscriptionPlanChange, UUID(key.source_fact_id))
        if change is None or change.tenant_id != tenant_id:
            return None
        # an unpaid difference that was dropped is not asked any more; what
        # is paid or waits for its invoice is read as it was
        if change.state == "applied" and (
            change.closed or past_the_stop(db, tenant_id, change, datetime.now(UTC))
        ):
            found = charge_state(db, tenant_id, key)
            if found is None or found.state not in ("paid", "invoiced"):
                return None
        charge = change_charge(db, change)
        if charge is None:
            return None
        n = int(more or 0)
        charge = _version_of(charge, change.asked_again or [], n, change.asked_spans)
        sold = db.get(SubscriptionContract, change.contract_id)
        # charged by another system: what isn't read back is never asked
        if elsewhere(sold):
            return None
        if charge is None or sold is None:
            return charge
        if n and sold.once_stop and str(sold.status) in ENDED:
            return None
        return _used_only(db, tenant_id, sold, change, charge, n)
    if head == SETUP:
        sold = db.get(SubscriptionContract, UUID(key.source_fact_id))
        if (
            sold is None
            or sold.tenant_id != tenant_id
            or elsewhere(sold)
            or (str(sold.status) in ENDED and _never_ran(sold))
        ):
            return None
        charge = _setup_charge(db, tenant_id, sold)
        if charge is None:
            return None
        n = int(more or 0)
        if n and sold.once_stop and str(sold.status) in ENDED:
            return None
        return _version_of(charge, sold.setup_asked_again or [], n)
    number, again = _of(key.source_fact_version)
    asked = db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == UUID(key.source_fact_id),
            SubscriptionLineCharge.number == number,
        )
    ).one_or_none()
    if asked is None or asked.again != again:
        return None
    contract = db.get(SubscriptionContract, asked.contract_id)
    if contract is None or contract.tenant_id != tenant_id or elsewhere(contract):
        return None
    if contract.held_for_payment:
        return None
    # a person said at ending that this one is not asked any more
    if again and asked.void_again is False and str(contract.status) in ENDED:
        return None
    # A period that has its dates is owed also when the service has ended since.
    paused_charged = (
        str(contract.status) == "paused"
        and contract.causes == Cause.holiday.value
        and _pause_charged(db, tenant_id)
    )
    # a person's "bill it again" is owed whatever the service does now
    still = str(contract.status) in STILL_ASKED or paused_charged or bool(again)
    used_until = None
    if (asked.starts_at is None or asked.period_index is None) and not still:
        # A service that was never stopped and has ended: the days it was used
        # are still asked, with no date to pay by. Nothing of one that never ran.
        if (
            asked.starts_at is None
            or str(contract.status) not in ENDED
            or contract.ended_on is None
            or _never_ran(contract)
        ):
            return None
        # the day it ended is not a used day, as when unused days are credited
        ended = company_midnight(db, tenant_id, contract.ended_on)
        if ended <= _stored_utc(asked.starts_at):
            return None
        if asked.ends_at is not None and ended < _stored_utc(asked.ends_at):
            used_until = ended
    versions = _versions(db, tenant_id, contract.id)
    # waiting for money: today's terms; asked again: the price agreed then
    if asked.starts_at is None and not again:
        at = max(_stored_utc(asked.due_at), datetime.now(UTC))
        version = _in_force(versions, at)
    else:  # a period that has its dates keeps its terms
        version = next((v for v in versions if v.id == asked.contract_version_id), None)
    if version is None:
        return None
    line = _line(db, tenant_id, version.id, asked.contract_line_key)
    if line is None:
        return None
    advance_again = bool(again) and asked.period_index is None
    if advance_again:
        used_until = _used_part(db, tenant_id, contract, version, asked)
    charge = _charge(contract, version, line, asked, used_until)
    if charge is None or charge.price.amount == 0:
        return None
    if (
        advance_again
        and not line.add_on
        and str(contract.status) not in ENDED
        and _newest(db, tenant_id, asked)
        and not never_stopped_for_money(db, tenant_id, contract.id)
    ):  # asked again, it is still what keeps the service on
        charge = replace(charge, service_ref=str(contract.id))
    return charge


def charge_begun(db: Session, tenant_id: UUID, key: ChargeKey) -> datetime | None:
    """From which moment the run may ask this charge, where its own dates say
    something else: a difference for a dearer plan from the change, a line loaded
    at moving in, under the first switch, from that switch's day."""
    head = key.source_fact_version.partition(".")[0]
    if head == "0":
        change = db.get(SubscriptionPlanChange, UUID(key.source_fact_id))
        if change is None or change.tenant_id != tenant_id:
            return None
        return _stored_utc(change.changed_at)
    if head == SETUP:
        return None  # the one-time price's dates are its own
    day = charging_from(db, tenant_id)
    if day is None:
        return None
    first = company_midnight(db, tenant_id, day)
    line = _asked(db, tenant_id, UUID(key.source_fact_id))
    return first if carried_now(db, tenant_id, line, first) else None


def one_time_paid(db: Session, tenant_id: UUID, contract: Any) -> bool:
    """A service that never ran and has its one-time price paid or invoiced."""
    if not contract.setup_price or contract.setup_due is None:
        return False
    if not _never_ran(contract):
        return False
    return bool(one_time_in(db, tenant_id, contract))


def one_time_in(
    db: Session, tenant_id: UUID, contract: Any
) -> list[tuple[ChargeKey, Decimal, Decimal]]:
    """What of the one-time price is paid or invoiced, over every version it was
    asked in: (the charge, the part of its invoice still in, that amount)."""
    if not charged_here():
        return []
    asked = list(contract.setup_asked_again or [])
    base = _setup_charge(db, tenant_id, contract)
    found = []
    for n, key in enumerate(setup_keys(contract)):
        state = charge_state(db, tenant_id, key)
        if state is None or state.state not in ("paid", "invoiced"):
            continue
        if n:
            price = _amount(asked[n - 1])
        else:
            price = contract.setup_price if base is None else base.price.amount
        gone = Decimal(0) if base is None else _went_back(db, tenant_id, base, n)
        left = price - gone
        if left > 0:
            found.append((key, left / price, left))
    return found


def one_time_undecided(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    """Whether a person has still to say what of it comes back."""
    contract = db.get(SubscriptionContract, contract_id)
    return (
        contract is not None
        and contract.tenant_id == tenant_id
        and contract.setup_back is None
        and str(_setting(db, tenant_id, SETUP_NEVER_RAN)) == "ask"
        and one_time_paid(db, tenant_id, contract)
    )


def something_waits(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    """A charge of this service still waits for money."""
    for line_key in _charged_lines(db, tenant_id, contract_id):
        for row in _asked(db, tenant_id, line_key):
            state = line_state(db, tenant_id, row)
            if state is not None and state.state == "waiting":
                return True
    contract = db.get(SubscriptionContract, contract_id)
    if contract is None or not charged_here():
        return False
    one_time = charge_state(db, tenant_id, setup_keys(contract)[-1])
    return one_time is not None and one_time.state == "waiting"


def add_on_on(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    line_key: UUID,
    now: datetime,
) -> bool:
    """Whether an add-on gives what it adds: as set, one paid ahead only once
    it is paid. Of a customer who pays after use it is on whatever became of
    its last bill."""
    if not _setting(db, tenant_id, ADD_ON_AFTER_PAYMENT):
        return True
    # paid for elsewhere: it gives what it adds
    if elsewhere(db.get(SubscriptionContract, contract_id)):
        return True
    history = _asked(db, tenant_id, line_key)
    if history:
        # answered "bill again": it keeps what it had until it is asked
        if history[-1].free or history[-1].ask_again:
            return True
        state = line_state(db, tenant_id, history[-1])
        if state is not None:
            if state.state in ("paid", "invoiced"):
                return True
            # credited by a person: the money did come in, nothing is owed
            if state.state == "taken_back" and not state.money_went_back:
                return True
    elif charging_since(db, tenant_id, now) is None:
        return True  # never asked, and nobody could pay for it
    return _pays_after_use(db, tenant_id, contract_id, now)


def _pays_after_use(
    db: Session, tenant_id: UUID, contract_id: UUID, now: datetime
) -> bool:
    contract = db.get(SubscriptionContract, contract_id)
    if contract is None or contract.billing_account_id is None:
        return False
    try:
        return needs_period(db, tenant_id, contract.billing_account_id, now)
    except refusals():
        return False


def stop_ends_billing(db: Session, tenant_id: UUID, key: ChargeKey) -> bool:
    """A prepaid period of a running service: stopped, no later period of it is
    ever asked (D-1899)."""
    if key.source_fact_version.partition(".")[0] in ("0", SETUP):
        return False
    found = db.execute(
        select(SubscriptionContract.status, SubscriptionLineCharge.period_index)
        .join(
            SubscriptionLineCharge,
            SubscriptionLineCharge.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == UUID(key.source_fact_id),
            SubscriptionLineCharge.number == _of(key.source_fact_version)[0],
        )
    ).first()
    return found is not None and found[1] is None and str(found[0]) not in ENDED


def may_stop_asking(db: Session, tenant_id: UUID, key: ChargeKey) -> bool:
    """Only for a service that has ended: a running one would be asked again,
    or run on with nothing to pay."""
    if key.source_fact_version.partition(".")[0] in ("0", SETUP):
        return False
    status = db.scalar(
        select(SubscriptionContract.status)
        .join(
            SubscriptionLineCharge,
            SubscriptionLineCharge.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == UUID(key.source_fact_id),
            SubscriptionLineCharge.number == _of(key.source_fact_version)[0],
        )
    )
    return status is not None and str(status) in ENDED


def _not_here() -> ConflictError:
    """D-1143: a yes would wait for a run that never comes."""
    return ConflictError(
        "Another system charges this service: say who charges it first",
        code="blocked",
    )


def _answer_setup(
    db: Session, tenant_id: UUID, key: ChargeKey, n: int, again: bool
) -> bool:
    """A voided one-time price: asked once more, or let go. Either way the
    service no longer waits for that invoice."""
    contract = db.scalars(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == UUID(key.source_fact_id),
        )
        .with_for_update()
    ).one_or_none()
    if contract is None:
        return False
    if again and elsewhere(contract):
        raise _not_here()
    asked = list(contract.setup_asked_again or [])
    state = charge_state(db, tenant_id, key)
    if (
        contract.setup_let_go
        or n > len(asked)
        or any(entry.startswith(f"v{n}:") for entry in asked)
        or state is None
        or getattr(state, "invoice_id", None) is None
    ):
        return False
    if not again:
        contract.setup_let_go = True
        db.flush()
        return True
    base = _setup_charge(db, tenant_id, contract)
    if base is None:
        return False
    amount = base.price.amount if not n else _amount(asked[n - 1])
    # what had gone back before the void is asked by the run already
    gone = getattr(
        state, "went_back" if base.price_includes_tax else "went_back_pre_tax", None
    )
    if gone is not None:
        amount -= gone.amount
    if amount <= 0:
        return False
    contract.setup_asked_again = [*asked, f"v{n}:{amount}"]
    db.flush()
    return True


def answer_voided(
    db: Session,
    tenant_id: UUID,
    key: ChargeKey,
    again: bool,
    actor_id: UUID | None,
    why: str,
) -> bool:
    """The answer to "bill this period again?", kept on the period before its
    invoice is voided. False: not a period of a service that is invoiced, or it
    was answered already."""
    head, _, more = key.source_fact_version.partition(".")
    if head == "0":
        return False
    if head == SETUP:
        return _answer_setup(db, tenant_id, key, int(more or 0), again)
    number, was = _of(key.source_fact_version)
    query = select(SubscriptionLineCharge).where(
        SubscriptionLineCharge.tenant_id == tenant_id,
        SubscriptionLineCharge.contract_line_key == UUID(key.source_fact_id),
        SubscriptionLineCharge.number == number,
    )
    found = db.scalars(query).one_or_none()
    if found is None:
        return False
    service = db.scalars(  # the service is locked first, money after
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == found.contract_id,
        )
        .with_for_update()
    ).one()
    if again and elsewhere(service):
        raise _not_here()
    if again and getattr(service, "nothing_more_at", None) is not None:
        return False  # the run passes this service: billed by hand
    row = db.scalars(query.with_for_update()).one()
    if row.again != was or row.free or row.ask_again:
        return False
    state = line_state(db, tenant_id, row)
    if state is None or getattr(state, "invoice_id", None) is None:
        return False
    if again and row.period_index is None:
        # paid in advance was made at the terms of the day it was paid
        invoiced = next(
            (
                version
                for version in _versions(db, tenant_id, row.contract_id)
                if str(version.version) == state.contract_version
            ),
            None,
        )
        if invoiced is None:
            return False  # its price isn't known: billed by hand
        row.contract_version_id = invoiced.id
    row.void_again, row.void_by, row.void_why = again, actor_id, why[:400]
    row.void_at = datetime.now(UTC)
    # the voided invoice's period: it may be shorter than the one first asked
    row.starts_at = state.starts_at or row.starts_at or row.due_at
    row.ends_at = state.ends_at or row.ends_at or row.starts_at
    if again:
        row.again += 1
        row.ask_again = True
    else:  # nothing to pay: every run reads it as a period dealt with
        row.free = True
    db.flush()
    return True


def _asked_again(
    db: Session,
    tenant_id: UUID,
    billing_account_id: UUID,
    report: AccountReport,
    saving: bool,
) -> list[Charge]:
    """The voided periods somebody said to bill again, each once, whatever their
    age and whether the service still runs."""
    services = (
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id == billing_account_id,
            SubscriptionContract.id.in_(_waiting_to_be_asked(tenant_id)),
            SubscriptionContract.charged_elsewhere.is_(False),
            SubscriptionContract.nothing_more_at.is_(None),
        )
        .order_by(SubscriptionContract.id)
    )
    locked = db.scalars(services.with_for_update() if saving else services).all()
    if not locked:
        return []
    rows = db.scalars(
        select(SubscriptionLineCharge)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id.in_([one.id for one in locked]),
            SubscriptionLineCharge.ask_again.is_(True),
        )
        .order_by(SubscriptionLineCharge.due_at, SubscriptionLineCharge.number)
    ).all()
    found: list[Charge] = []
    for row in rows:
        charge = read_charge(db, tenant_id, _row_key(row))
        if charge is None:
            report.unpriced.append(row.contract_line_key)
            continue
        found.append(charge)
        report.asked.append(row.contract_line_key)
        report.charges.append((row.contract_id, charge))
        if saving:
            row.ask_again = False
    return found


def elsewhere_days(
    db: Session, tenant_id: UUID, key: ChargeKey, first: date, last: date
) -> tuple[date | None, date | None] | None:
    """For a service another system charges: the days from ``first`` to ``last``
    on which it ran, by its own start and end. None: charged here."""
    contract_id = contract_of(db, tenant_id, key)
    contract = (
        None if contract_id is None else db.get(SubscriptionContract, contract_id)
    )
    if contract is None or contract.tenant_id != tenant_id or not elsewhere(contract):
        return None
    if contract.started_on is None:
        return None, None
    first = max(first, contract.started_on)
    if contract.ended_on is not None:  # the day it ended is not a used day
        last = min(last, contract.ended_on - timedelta(days=1))
    return (first, last) if first <= last else (None, None)


def really_began(db: Session, tenant_id: UUID, key: ChargeKey) -> datetime | None:
    """When what this charge is of began, asked after a restore alone: a one-time
    price is of the service from its first day, a difference for a dearer plan of
    the change. Every other charge: its own dates."""
    if key.source_system != SOURCE_SYSTEM:
        return None
    head = key.source_fact_version.partition(".")[0]
    if head == "0":
        change = db.get(SubscriptionPlanChange, UUID(key.source_fact_id))
        if change is None or change.tenant_id != tenant_id:
            return None
        return _stored_utc(change.changed_at)
    if head != SETUP:
        return None
    versions = _versions(db, tenant_id, UUID(key.source_fact_id))
    return _stored_utc(versions[0].starts_at) if versions else None


def in_use_from(db: Session, tenant_id: UUID, key: ChargeKey) -> date | None:
    """From which day the service of this charge was in use; None: never. One
    that starts with its sale is in use from the start of any period. A one-time
    price and a plan difference have no used days: what never came in of them is
    asked again as it is."""
    version = key.source_fact_version
    if key.source_system != SOURCE_SYSTEM:
        return date.min
    if version.partition(".")[0] in ("0", SETUP):
        return None
    rows = _asked(db, tenant_id, UUID(key.source_fact_id))
    if not rows:
        return date.min
    contract = db.get(SubscriptionContract, rows[0].contract_id)
    if contract is None or contract.tenant_id != tenant_id:
        return date.min
    if contract.count_rule is None:
        return date.min
    return cast("date | None", contract.started_on)


def begin_paid_days(db: Session, contract: Any, now: datetime) -> None:
    """Where the subscription counts from the day it works: its periods count
    from today, and days paid before it worked are still to come. No money
    moves. Called before the contract says it has started."""
    tenant_id = contract.tenant_id
    if contract.started_on is not None or contract.count_rule != "works":
        return
    today = company_day(db, tenant_id, now)
    lines = _charged_lines(db, tenant_id, contract.id)
    if all(
        row.period_index is None
        for line_key in lines
        for row in _asked(db, tenant_id, line_key)
    ):
        # nothing was billed after use before this day: periods count from it
        contract.counts_from = company_midnight(db, tenant_id, today)
    moved: dict[str, int] = {}
    for line_key in lines:
        last = _asked(db, tenant_id, line_key)[-1]
        if last.period_index is not None:
            continue  # billed after use: counted from the start by the run
        state = line_state(db, tenant_id, last)
        if state is None or state.starts_at is None or _never_came_in(state):
            continue  # not paid yet: the days begin when it is
        waited = (today - company_day(db, tenant_id, state.starts_at)).days
        more = waited - last.moved_days
        if more > 0:
            last.moved_days += more
            moved[str(line_key)] = more
        for change in db.scalars(
            select(SubscriptionPlanChange).where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.contract_line_key == line_key,
                SubscriptionPlanChange.state == "waiting",
            )
        ):
            change.days_moved = max(change.days_moved, last.moved_days)
    if moved:
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            action=PAID_DAYS_MOVED_EVENT,
            entity_type="subscription",
            entity_id=str(contract.id),
            details={"waited_for_installation": moved},
        )


def installed_start(
    db: Session, contract: Any, now: datetime
) -> tuple[str, datetime] | None:
    """What an installation finished at ``now`` does to this subscription's
    paid time: ``("prepaid", from)``, ``("postpaid", from)`` or ``("unpaid",
    now)`` for one that keeps waiting for its money. None: its start does not
    wait for an installation."""
    tenant_id = contract.tenant_id
    if str(contract.status) != "waiting" or contract.count_rule is None:
        return None
    if elsewhere(contract):  # no money is asked first
        return "elsewhere", now
    if contract.billing_account_id is None:
        return None
    try:
        prepaid = not needs_period(db, tenant_id, contract.billing_account_id, now)
    except refusals():
        return None
    if not prepaid:
        return "postpaid", now
    lines = _charged_lines(db, tenant_id, contract.id)
    if not lines:
        return "unpaid", now
    from_paid: list[datetime] = []
    for line_key in lines:
        state = line_state(db, tenant_id, _asked(db, tenant_id, line_key)[-1])
        if (
            state is None
            or state.ends_at is None
            or _never_came_in(state)
            or _voided_unanswered(state)
        ):
            return "unpaid", now
        if state.starts_at is not None:
            from_paid.append(_stored_utc(state.starts_at))
    if contract.setup_price and _setup_missing(db, tenant_id, contract):
        return "unpaid", now
    # counted from the later of installed and paid
    if from_paid and max(from_paid) > _stored_utc(now):
        return "prepaid", max(from_paid)
    return "prepaid", now


def start_installed(ctx: ListContext, contract_id: UUID, key: Key) -> bool:
    """The installation is finished: start the waiting service. Money comes
    first for prepaid, so one that is not paid yet keeps waiting."""
    db, tenant_id = ctx.db, ctx.tenant_id
    contract = db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    found = None if contract is None else installed_start(db, contract, ctx.now)
    if found is None or found[0] == "unpaid":
        return False
    if found[1] != ctx.now:
        ctx = replace(ctx, now=found[1])
    carry_out(
        ctx,
        SubscriptionContract,
        "activate",
        contract_id,
        key=key,
        reason="Installation finished",
    )
    return True


def _setup_missing(db: Session, tenant_id: UUID, contract: Any) -> bool:
    """Whether any part of the one-time price is not there, over all versions."""
    if getattr(contract, "setup_let_go", False):
        return False
    asked = list(contract.setup_asked_again or [])
    base = None
    if asked:
        base = _setup_charge(db, tenant_id, contract)
        if base is None:
            return True
    for n, key in enumerate(setup_keys(contract)):
        state = charge_state(db, tenant_id, key)
        if state is None:
            return True
        unknown = getattr(state, "went_back_unclear", None)
        if unknown is not None:
            told = getattr(contract, "bounce_told", None) or {}
            dealt = getattr(contract, "bounce_waits_since", None) is None
            if not (
                dealt and Decimal(told.get(str(contract.id), "0")) >= unknown.amount
            ):
                return True
            continue  # a person said it is dealt with
        back = getattr(state, "went_back", None)
        if state.state in ("paid", "invoiced"):
            if back and not asked:
                return True
        elif not (
            (state.state == "taken_back" and back and asked)
            or (
                state.state == "withdrawn"
                and any(entry.startswith(f"v{n}:") for entry in asked)
            )
        ):
            return True
    return base is not None and _owed_again(db, tenant_id, base, asked) > 0


def _setup_came_back(db: Session, tenant_id: UUID, contract: Any) -> bool:
    """The one-time price was asked, and its charge is credited or withdrawn."""
    if not contract.setup_price or contract.setup_due is None:
        return False
    state = charge_state(db, tenant_id, setup_keys(contract)[-1])
    return state is not None and state.state in ("taken_back", "withdrawn")


def _before_the_stop(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    row: Any,
    state: Any,
    as_of: datetime,
    saving: bool,
    charge: Charge | None = None,
) -> bool:
    """Money went back on a running prepaid service. The new period, whose
    waiting stops it, is asked only full days after the customer was told: at
    least one, or the setting's. Prepaid never owes: this is no reminder."""
    bounced = getattr(state, "bounced_at", None)
    if bounced is None or state.ends_at is None:
        return False
    if not stops_apply(db, tenant_id):
        return False  # nothing stops, so nothing waits for a message
    # the calculation the charge itself uses, at today's tax
    needs = None if charge is None else total_again(db, tenant_id, charge)
    # a total that can't be worked out is not money that is there
    if (charge is None or needs is not None) and money_is_there(
        db, tenant_id, contract, row, as_of, needs
    ):
        return False  # money is there: nothing would stop
    if saving and needs is not None:
        row.bounce_needs = needs
    days = max(int(str(_setting(db, tenant_id, PREPAID_WARN_DAYS) or 0)), 1)
    if not _BOUNCE_WARNING:  # no messages are composed: counted from the bounce
        return not full_days_since(_stored_utc(bounced), days, as_of)
    if not saving:
        handed = row.bounce_told_at
        return handed is None or not full_days_since(_stored_utc(handed), days, as_of)
    paid = state.ends_at + timedelta(days=row.moved_days)
    today = company_day(db, tenant_id, as_of)
    if row.bounce_stop_on is None:
        row.bounce_stop_on = max(
            company_day(db, tenant_id, paid), today + timedelta(days=days)
        )
    handed = _BOUNCE_WARNING[0](db, tenant_id, contract, row, row.bounce_stop_on, as_of)
    if handed == NOBODY_REACHED:
        return False  # asked now; the stop itself asks the same question
    if handed is None:
        if row.bounce_stop_on <= today:
            row.bounce_stop_on = None  # its day passed unsent: given anew
        return True
    row.bounce_told_at = handed
    return not full_days_since(_stored_utc(handed), days, as_of)


def money_is_there(
    db: Session,
    tenant_id: UUID,
    contract: Any,
    row: Any,
    as_of: datetime,
    needs: Decimal | None,
) -> bool:
    """Whether the account's money pays this period at what it would be asked
    now, together with what the account's other services run out of by then."""
    if contract.billing_account_id is None:
        return False
    days = max(int(str(_setting(db, tenant_id, PREPAID_WARN_DAYS) or 0)), 1)
    rows = db.scalars(
        select(SubscriptionLineCharge)
        .join(
            SubscriptionContract,
            SubscriptionContract.id == SubscriptionLineCharge.contract_id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id == contract.billing_account_id,
            SubscriptionContract.status.in_(PREPAID_CHARGED),
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key != row.contract_line_key,
        )
        .order_by(SubscriptionLineCharge.number)
    ).all()
    beside, those = [], []
    for other in {found.contract_line_key: found for found in rows}.values():
        if other.free or never_stopped_for_money(db, tenant_id, other.contract_id):
            continue
        state = line_state(db, tenant_id, other)
        if state is not None and (
            # they need the same money again, whatever day they ran to
            state.state in ("taken_back", "waiting")
            or (
                state.state in ("paid", "invoiced")
                and state.ends_at is not None
                and state.ends_at + timedelta(days=other.moved_days)
                <= as_of + timedelta(days=days)
            )
        ):
            beside.append(_row_key(other))
            those.append(other)
    return covers_again(
        db,
        tenant_id,
        contract.billing_account_id,
        _row_key(row),
        needs=needs,
        beside=beside,
        held=_set_aside(db, tenant_id, contract.billing_account_id, [row, *those]),
    )


def _set_aside(
    db: Session, tenant_id: UUID, account_id: UUID, lasts: Sequence[Any]
) -> dict[ChargeKey, Decimal]:
    """What is held, paid ahead, for the period after each of ``lasts``, under
    that charge's key: a customer who set it aside isn't told it is missing."""
    found = {}
    for last in lasts:
        bought = live_period(db, tenant_id, last.contract_line_key)
        if (
            bought is not None
            and bought.state == "held"
            and bought.number == last.number + 1
            and bought.billing_account_id == account_id
        ):
            found[_row_key(last)] = Decimal(bought.total)
    return found


def unpaid_asked_again(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> list[SubscriptionLineCharge]:
    """Periods a person said to bill again, not paid, and not decided on."""
    rows = db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract_id,
            SubscriptionLineCharge.again > 0,
            SubscriptionLineCharge.void_again.is_(True),
            SubscriptionLineCharge.void_kept.is_(False),
        )
    ).all()
    found = []
    for row in rows:
        state = None if row.ask_again else line_state(db, tenant_id, row)
        if state is None or state.state in ("waiting", "needs_a_look"):
            found.append(row)
    return found


def answer_unpaid(db: Session, tenant_id: UUID, contract_id: UUID, keep: bool) -> int:
    """Whether those stay asked once the service has ended. How many."""
    rows = unpaid_asked_again(db, tenant_id, contract_id)
    for row in rows:
        if keep:
            row.void_kept = True
        else:
            row.void_again = False
    db.flush()
    return len(rows)


def mark_charging_off(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A waiting service billed after use becomes active when the run charges
    it: while charging is off, it says that is why it waits."""
    if not _setting(db, tenant_id, INVOICE_WAITING):
        return
    for contract in db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id.is_not(None),
            SubscriptionContract.status == "waiting",
            SubscriptionContract.count_rule.is_(None),
            SubscriptionContract.charged_elsewhere.is_(False),
        )
    ):
        try:
            if needs_period(db, tenant_id, contract.billing_account_id, now):
                contract.not_charged = NotCharged.charging_is_off
        except refusals():
            continue  # the account has no terms: said once charging runs
    db.flush()


def _later_due(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    with_line: list[SubscriptionContractVersion],
    history: list[SubscriptionLineCharge],
    as_of: datetime,
    following: Any,
) -> list[Charge]:
    """The periods due after the one just worked out, saved nowhere.
    ``following(history=...)`` finds the next of a service billed after use;
    None: paid ahead and never stopped, so they run on from each other."""
    found: list[Charge] = []
    line_key = history[-1].contract_line_key
    for _ in range(_MAX_PERIODS):
        if following is None:
            starts = history[-1].ends_at
            if starts is None or starts > as_of:
                break
            version = _in_force(with_line, max(starts, datetime.now(UTC)))
            if version is None:
                break
            ends = invoice_period(
                cadence=_cadence_from(version), contract_start=starts, index=0
            ).ends_at
            index, due = None, starts
        else:
            later = following(history=history)
            if later is None:
                break
            version, index, starts, ends, due, _skipped = later
        line = _line(db, tenant_id, version.id, line_key)
        if line is None or (
            contract.planned_step == "end"
            and contract.planned_on < company_day(db, tenant_id, starts)
        ):
            break
        row = SubscriptionLineCharge(
            tenant_id=tenant_id,
            contract_id=contract.id,
            contract_version_id=version.id,
            contract_line_key=line_key,
            number=history[-1].number + 1,
            period_index=index,
            starts_at=starts,
            ends_at=ends,
            due_at=due,
        )
        row.discounted = _discounted(
            db, tenant_id, line, history, company_day(db, tenant_id, starts)
        )
        charge = _charge(contract, version, line, row)
        if charge is None:
            break
        if charge.price.amount:
            found.append(charge)
        history.append(row)
    return found


def _later_used(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    report: AccountReport,
    since_from: datetime,
    saving: bool,
) -> list[Charge]:
    """A service never stopped for money, and ended: only one charge waits at a
    time, so the periods it ran on after that one are asked now, each its own,
    with no date to pay by. The last is cut to the days used."""
    if (
        contract.ended_on is None
        or _never_ran(contract)
        or not never_stopped_for_money(db, tenant_id, contract.id)
    ):
        return []
    # the day it ended is not a used day, as when unused days are credited
    ended = company_midnight(db, tenant_id, contract.ended_on)
    versions = _versions(db, tenant_id, contract.id)
    charges: list[Charge] = []
    for line_key in _charged_lines(db, tenant_id, contract.id):
        history = _asked(db, tenant_id, line_key)
        last = history[-1]
        if (
            last.period_index is not None
            or last.starts_at is None
            or last.ends_at is None
        ):
            continue
        state = line_state(db, tenant_id, last)
        if state is None or _credited_newest(
            db, tenant_id, contract.id, last, state, True, saving
        ):
            report.waiting.append(line_key)
            if _named_nowhere(state):
                report.unbilled.append(line_key)
            continue
        begins = (
            _goes_on_from(state, last.moved_days)
            if state.ends_at
            else _stored_utc(last.ends_at) + timedelta(days=last.moved_days)
        )
        with_line = [
            v for v in versions if _line(db, tenant_id, v.id, line_key) is not None
        ]
        for _ in range(_MAX_PERIODS):
            version = _in_force(with_line, begins) if begins < ended else None
            line = (
                None if version is None else _line(db, tenant_id, version.id, line_key)
            )
            if version is None or line is None:
                break
            ends = invoice_period(
                cadence=_cadence_from(version), contract_start=begins, index=0
            ).ends_at
            if begins < since_from and not carried_now(
                db, tenant_id, history, since_from
            ):
                # after a said day the period is cut at the switch, not left out
                begins = since_from if said_row(history[-1]) else ends
                continue  # before charging was switched on: never asked
            row = SubscriptionLineCharge(
                tenant_id=tenant_id,
                contract_id=contract.id,
                contract_version_id=version.id,
                contract_line_key=line_key,
                number=history[-1].number + 1,
                period_index=None,
                due_at=begins,
                starts_at=begins,
                ends_at=ends,
            )
            row.discounted = _discounted(
                db, tenant_id, line, history, company_day(db, tenant_id, begins)
            )
            charge = _charge(
                contract, version, line, row, ended if ended < ends else None
            )
            if charge is None:
                if saving:
                    contract.not_charged = NotCharged.no_vat_category
                report.unpriced.append(line_key)
                break
            if charge.price.amount == 0:
                row.free = True
                report.free.append(line_key)
            else:
                charges.append(charge)
                report.asked.append(line_key)
                report.charges.append((contract.id, charge))
            if saving:
                db.add(row)
                db.flush()
            history.append(row)
            begins = ends
    return charges


def _let_go(db: Session, tenant_id: UUID, row: Any, state: Any) -> bool:
    """A period billed after use that a person stopped: it is never asked again,
    and the periods after it are asked as ever (D-1899)."""
    return (
        state is not None
        and state.state == "needs_a_look"
        and row.period_index is not None
        and charge_stopped(db, tenant_id, _row_key(row))
    )


def _named_nowhere(state: Any) -> bool:
    """Whether no waiting charge says why this line was not billed."""
    return state is None or state.state not in ("waiting", "needs_a_look")


def _final_periods(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    as_of: datetime,
    oldest: datetime,
    since_from: datetime | None,
    saving: bool,
    report: AccountReport,
) -> list[Charge]:
    """Every period used and not asked of an ended service billed after use.
    One that waits or needs a look is left to a person, and nothing around it."""
    if contract.ended_on is None:
        return []
    stops = company_midnight(db, tenant_id, contract.ended_on)
    begins = None if contract.counts_from is None else _stored_utc(contract.counts_from)
    versions = _versions(db, tenant_id, contract.id)
    line_keys = sorted(
        set(
            db.scalars(
                select(SubscriptionContractLine.contract_line_key).where(
                    SubscriptionContractLine.tenant_id == tenant_id,
                    SubscriptionContractLine.contract_version_id.in_(
                        [version.id for version in versions]
                    ),
                )
            )
        )
    )
    charges: list[Charge] = []
    for line_key in line_keys:
        with_line = [
            v for v in versions if _line(db, tenant_id, v.id, line_key) is not None
        ]
        history = list(_asked(db, tenant_id, line_key))
        state = line_state(db, tenant_id, history[-1]) if history else None
        if history and (
            state is None
            or (
                state.state in ("waiting", "needs_a_look")
                and not _let_go(db, tenant_id, history[-1], state)
            )
            or _credited_newest(
                db, tenant_id, contract.id, history[-1], state, False, saving
            )
        ):
            report.waiting.append(line_key)
            if _named_nowhere(state):
                report.unbilled.append(line_key)
            continue
        withdrawn = state is not None and state.state == "withdrawn"
        paid_until = None
        ran = next((r for r in reversed(history) if r.period_index is None), None)
        if ran is not None:
            paid = line_state(db, tenant_id, ran)
            if paid is not None and paid.ends_at is not None:
                paid_until = _goes_on_from(paid, ran.moved_days)
        left_out: list[tuple[datetime, datetime]] = []
        for _ in range(_MAX_PERIODS):
            gap: list[tuple[datetime, datetime]] = []
            found = _next_postpaid(
                with_line,
                history,
                withdrawn,
                as_of,
                oldest,
                paid_until,
                begins,
                stops=stops,
                keep_end=True,
                since_from=since_from,
                unanswered=gap,
                carried=carried_now(db, tenant_id, history, since_from),
                too_old=left_out,
            )
            if found is None:
                if gap:
                    report.unanswered.append(line_key)
                break
            version, index, starts, ends, due, _skipped = found
            line = _line(db, tenant_id, version.id, line_key)
            assert line is not None
            row = SubscriptionLineCharge(
                tenant_id=tenant_id,
                contract_id=contract.id,
                contract_version_id=version.id,
                contract_line_key=line_key,
                number=history[-1].number + 1 if history else 1,
                period_index=index,
                starts_at=starts,
                ends_at=ends,
                due_at=due,
            )
            row.discounted = _discounted(
                db, tenant_id, line, history, company_day(db, tenant_id, starts)
            )
            charge = _charge(contract, version, line, row)
            if charge is None:
                report.unpriced.append(line_key)
                break
            if charge.price.amount == 0:
                row.free = True
            else:
                charges.append(charge)
            if saving:
                db.add(row)
                db.flush()
            history.append(row)
            withdrawn = False
        if left_out:
            report.too_old.append(line_key)
    return charges


_TOO_OLD: Final = "older than the days a run looks back"
#: Why a closing statement is refused, with the way out of each (D-1903).
_BY_HAND: Final = (
    'invoice by hand what is owed and press "Nothing more is billed" on the service'
)
_ROADS: Final = {
    "has no VAT category": _BY_HAND,
    _TOO_OLD: _BY_HAND,
    "has days nobody charged: ask them or leave them": "say it on the service",
    "Last day charged elsewhere not said": "say it on the service",
    "was not billed and nobody said what happens": (
        'answer it on the service, or press "Nothing more is billed"'
    ),
}


def _still_to_bill_again(
    db: Session, tenant_id: UUID, contract_id: UUID, report: AccountReport
) -> list[UUID]:
    """A period voided to be billed again, older than the newest one, is asked by
    the run alone: a closing statement and "Nothing more is billed" name it too
    (D-1937). Returns the lines named as waiting by this alone."""
    added: list[UUID] = []
    for line_key in db.scalars(
        select(SubscriptionLineCharge.contract_line_key)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract_id,
            SubscriptionLineCharge.ask_again.is_(True),
        )
        .distinct()
    ).all():
        if line_key in report.unbilled:
            continue
        if line_key not in report.waiting:
            report.waiting.append(line_key)
            added.append(line_key)
        report.unbilled.append(line_key)
    return added


def _blocking(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    report: AccountReport,
) -> list[tuple[str, str]]:
    """What of this service a closing statement would leave out without a word:
    every reason but a waiting charge, which money-flows names, and a stopped
    one, which is the answer."""
    nowhere = AccountReport(
        unpriced=report.unpriced,
        too_old=report.too_old,
        unanswered=report.unanswered,
    )
    named = _skipped(db, tenant_id, contract, nowhere)
    lost = AccountReport(waiting=report.unbilled)
    return named + [
        (what, "was not billed and nobody said what happens")
        for what, _ in _skipped(db, tenant_id, contract, lost)
    ]


def _with_road(left: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [
        (what, f"{why}: {_ROADS[why]}" if why in _ROADS else why) for what, why in left
    ]


def _skipped(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    report: AccountReport,
) -> list[tuple[str, str]]:
    """``(what, why)`` of each line of this service that could not be billed."""
    reasons = (
        [(key, "waits for money or needs a look") for key in report.waiting]
        + [(key, "has no VAT category") for key in report.unpriced]
        + [(key, _TOO_OLD) for key in report.too_old]
        + [
            (key, "has days nobody charged: ask them or leave them")
            for key in report.unanswered
        ]
    )
    said = []
    for line_key, why in reasons:
        name = db.scalar(
            select(SubscriptionContractLine.description)
            .where(
                SubscriptionContractLine.tenant_id == tenant_id,
                SubscriptionContractLine.contract_line_key == line_key,
            )
            .limit(1)
        )
        said.append((str(name), why))
    return said


def _not_said(
    db: Session, tenant_id: UUID, billing_account_id: UUID
) -> list[tuple[str, str]]:
    """Ended services another system still charges: nothing of theirs is asked
    until somebody says the last day charged there."""
    found = db.scalars(
        select(SubscriptionContract.description).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id == billing_account_id,
            SubscriptionContract.status.in_(ENDED),
            SubscriptionContract.charged_elsewhere.is_(True),
            SubscriptionContract.nothing_more_at.is_(None),
        )
    )
    return [
        (str(name or "A service"), "Last day charged elsewhere not said")
        for name in found
    ]


def final_charges(
    ctx: ListContext,
    billing_account_id: UUID,
    *,
    saving: bool,
    skipped: list[tuple[str, str]] | None = None,
    blocking: list[tuple[str, str]] | None = None,
    only: UUID | None = None,
    named_apart: bool = False,
) -> list[Charge]:
    """What the ended services of one account have used and nobody has asked,
    for a person's final bill: asked whether or not charging is on. Billed after
    use, no further back than a run looks (the last part whenever it was).
    ``saving=False`` writes and locks nothing; with it, the rows are kept, so a
    second press finds nothing. ``blocking`` gets what a closing statement must
    not go out without; ``only`` asks about one service. ``named_apart``: the
    caller shows the periods voided to be billed again itself, so ``skipped``
    says no "waits" for them."""
    db, tenant_id, as_of = ctx.db, ctx.tenant_id, ctx.now
    not_said = [] if only is not None else _not_said(db, tenant_id, billing_account_id)
    if skipped is not None:
        skipped.extend(not_said)
    if blocking is not None:
        blocking.extend(_with_road(not_said))
    query = _ended_of(tenant_id, billing_account_id)
    if only is not None:
        query = query.where(SubscriptionContract.id == only)
    contracts = db.scalars(query.with_for_update() if saving else query).all()
    if not contracts:
        return []
    try:
        prepaid = not needs_period(db, tenant_id, billing_account_id, as_of)
    except refusals():
        if not all(_never_ran(contract) for contract in contracts):
            unset = [("The account", "has no terms: set how it pays")]
            for told in (skipped, blocking):
                if told is not None:
                    told.extend(unset)
        return []
    switched = charging_from(db, tenant_id)
    floor = None if switched is None else company_midnight(db, tenant_id, switched)
    charges: list[Charge] = []
    for contract in contracts:
        if _never_ran(contract):
            continue
        report = AccountReport()
        if prepaid:
            found = _later_used(
                db,
                tenant_id,
                contract,
                report,
                floor or datetime.min.replace(tzinfo=UTC),
                saving,
            )
        else:
            found = _final_periods(
                db,
                tenant_id,
                contract,
                as_of,
                _since(db, tenant_id, as_of),
                floor,
                saving,
                report,
            )
        added = _still_to_bill_again(db, tenant_id, contract.id, report)
        said = report
        if named_apart:
            waiting = [key for key in report.waiting if key not in added]
            said = replace(report, waiting=waiting)
        left = _skipped(db, tenant_id, contract, said)
        refusing = _blocking(db, tenant_id, contract, report)
        versions = _versions(db, tenant_id, contract.id)
        if (
            contract.setup_price
            and contract.setup_due is None
            and getattr(contract, "setup_let_go", False) is not True
            and versions
            and (
                floor is None
                or getattr(contract, "one_time_here", False) is True
                or _stored_utc(versions[0].starts_at) >= floor
            )
            and (found or _charged_lines(db, tenant_id, contract.id))
        ):
            one_time = _setup_charge(db, tenant_id, contract, (as_of, not prepaid))
            if one_time is not None:
                found.append(one_time)
                if saving:
                    contract.setup_due, contract.setup_dated = as_of, not prepaid
            else:
                left.append(("One-time price", "has no VAT category"))
                refusing.append(("One-time price", "has no VAT category"))
        if skipped is not None:
            skipped.extend(left)
        if blocking is not None:
            blocking.extend(_with_road(refusing))
        if saving:
            # what was left out stays owed, and the run comes back to it
            contract.end_owed = bool(left)
        charges.extend(found)
    if saving:
        db.flush()
    return charges


def charge_account(
    ctx: ListContext,
    billing_account_id: UUID,
    as_of: datetime,
    from_day: date,
    *,
    saving: bool = True,
    held_back: bool = False,
) -> AccountReport:
    """Ask for at most one due charge of each line of one account, nothing for
    before ``from_day``. ``saving=False`` works out the same and writes and
    locks nothing. ``held_back``, for a reading only: also the new period of a
    bounced one, which is not asked until the customer was told."""
    assert not (held_back and saving), "a held-back period is only ever read"
    db, tenant_id = ctx.db, ctx.tenant_id
    report = AccountReport()
    since_from = company_midnight(db, tenant_id, from_day)
    # The contracts are locked first, then money-flows is called.
    query = (
        select(SubscriptionContract)
        .where(
            _chargeable(
                tenant_id,
                company_day(db, tenant_id, _since(db, tenant_id, as_of)),
                _pause_charged(db, tenant_id),
            ),
            SubscriptionContract.billing_account_id == billing_account_id,
        )
        .order_by(SubscriptionContract.id)
    )
    contracts = db.scalars(query.with_for_update() if saving else query).all()
    if not contracts and not db.scalar(
        _waiting_to_be_asked(tenant_id)
        .join(
            SubscriptionContract,
            SubscriptionContract.id == SubscriptionLineCharge.contract_id,
        )
        .where(SubscriptionContract.billing_account_id == billing_account_id)
        .limit(1)
    ):
        return report
    # Which shape a charge has is money-flows' to say.
    try:
        prepaid = not needs_period(db, tenant_id, billing_account_id, as_of)
    except refusals():
        for contract in contracts if saving else ():
            contract.not_charged = NotCharged.no_account_terms
        db.flush()
        return report
    oldest = _since(db, tenant_id, as_of)
    invoice_waiting = bool(_setting(db, tenant_id, INVOICE_WAITING))
    charges: list[Charge] = []
    activate: list[UUID] = []
    #: periods paid ahead, each asked by itself and before the others
    ahead_paid: list[tuple[Any, Any, Any, Charge]] = []
    for contract in contracts:
        if contract.held_for_payment:
            if saving:
                contract.not_charged = NotCharged.waits_for_payment
            continue
        status = str(contract.status)
        allowed = PREPAID_CHARGED if prepaid else (*POSTPAID_CHARGED, *ENDED)
        # selected above only where a customer's own pause is charged
        if status == "paused" and contract.causes == Cause.holiday.value:
            allowed = (*allowed, "paused")
        waits = contract.count_rule is not None
        from_works = contract.count_rule == "works"
        not_started = (
            waits and contract.started_on is None and status in ("waiting", *ENDED)
        )
        ahead = not_started and prepaid
        if not_started and not prepaid and (from_works or status in ENDED):
            if saving:
                contract.end_owed = False
            continue  # billed from the day it starts; never, if it never did
        if ahead and status == "waiting":
            allowed = (*allowed, "waiting")  # prepaid pays first
        if prepaid and status in ENDED:
            before = len(report.waiting) + len(report.unpriced)
            charges.extend(
                _later_used(db, tenant_id, contract, report, since_from, saving)
            )
            if saving:
                contract.end_owed = len(report.waiting) + len(report.unpriced) > before
            continue
        if status not in allowed or (
            status == "waiting" and not (invoice_waiting or ahead)
        ):
            if saving and prepaid and status == "waiting":
                contract.not_charged = NotCharged.waits_for_start
            continue
        # this run would start it: ask whether it can, charge after
        if status == "waiting" and not waits and _cannot_start(ctx, contract):
            if saving:
                contract.not_charged = NotCharged.something_missing
            continue
        why: NotCharged | None = None
        if ahead and _setup_came_back(db, tenant_id, contract):
            why = NotCharged.waits_for_installation_price
        # of an ended service: something may still be to ask
        ending = not prepaid and status in ENDED and bool(contract.end_owed)
        busy = False
        versions = _versions(db, tenant_id, contract.id)
        line_keys = sorted(
            {
                line_key
                for version in versions
                for line_key in db.scalars(
                    select(SubscriptionContractLine.contract_line_key).where(
                        SubscriptionContractLine.tenant_id == tenant_id,
                        SubscriptionContractLine.contract_version_id == version.id,
                    )
                )
            }
        )
        for line_key in line_keys:
            with_line = [
                v for v in versions if _line(db, tenant_id, v.id, line_key) is not None
            ]
            history = _asked(db, tenant_id, line_key)
            state = None
            if history:
                state = line_state(db, tenant_id, history[-1])
                # A charge asked and not found is never asked a second time.
                if state is None or (
                    state.state in ("waiting", "needs_a_look")
                    and not _let_go(db, tenant_id, history[-1], state)
                ):
                    # answered "bill again" and not yet asked: it waits to be
                    again = state is None and history[-1].ask_again
                    why = (
                        NotCharged.waiting_for_money
                        if again or (state is not None and state.state == "waiting")
                        else NotCharged.needs_a_look
                    )
                    report.waiting.append(line_key)
                    if ending:  # nothing is asked around the open month
                        why, busy = NotCharged.last_part_held, True
                    continue
                if _credited_newest(
                    db, tenant_id, contract.id, history[-1], state, prepaid, saving
                ):
                    if status not in ENDED:
                        why = NotCharged.needs_a_look
                        report.waiting.append(line_key)
                    elif ending:
                        why, busy = NotCharged.last_part_held, True
                    continue
            if ahead and _voided_unanswered(state):
                if saving:
                    _leave_voided(history[-1])
                why = NotCharged.needs_a_look
                report.waiting.append(line_key)
                continue
            number = history[-1].number + 1 if history else 1
            withdrawn = state is not None and state.state == "withdrawn"
            if ahead and history and not (withdrawn or _never_came_in(state)):
                continue  # one period is paid ahead of installation, no more
            if prepaid:
                due = _stored_utc(with_line[0].starts_at)
                if history:
                    last = history[-1]
                    if withdrawn:
                        due = _stored_utc(last.due_at)
                    elif _let_go(db, tenant_id, last, state):
                        # stopped while billed after use: paid ahead from its end
                        due = _stored_utc(last.ends_at)
                    elif state is None or state.ends_at is None:
                        report.waiting.append(line_key)
                        continue
                    elif never_stopped_for_money(db, tenant_id, contract.id):
                        due = _goes_on_from(state, last.moved_days)
                    else:
                        due = state.ends_at + timedelta(days=last.moved_days)
                elif contract.started_on is not None:
                    # the first day owed: the later of its sale and its start
                    due = max(due, company_midnight(db, tenant_id, contract.started_on))
                if ahead:
                    due = max(due, as_of)  # however long the installation takes
                # a line loaded at moving in is asked from the day said, also
                # before the switch's day: those days are nobody else's
                carried = carried_now(db, tenant_id, history, since_from)
                if not carried:
                    due = max(due, since_from)  # nothing before the switch's day
                if not carried and history and said_row(history[-1]):
                    # days after a said day are never owed afterwards
                    today = company_day(db, tenant_id, as_of)
                    due = max(due, company_midnight(db, tenant_id, today))
                if due > as_of:
                    continue
                version = _in_force(with_line, max(due, datetime.now(UTC)))
                if version is None:
                    continue
                if not history and due < oldest:
                    why = NotCharged.period_too_old
                    report.too_old.append(line_key)
                    continue
                row = SubscriptionLineCharge(period_index=None, due_at=due)
            else:
                # Days already paid before the account changed are not billed.
                paid_until = None
                ran = next(
                    (row for row in reversed(history) if row.period_index is None),
                    None,
                )
                if ran is not None:
                    paid = line_state(db, tenant_id, ran)
                    if paid is not None and paid.ends_at is not None:
                        paid_until = _goes_on_from(paid, ran.moved_days)
                begins = (
                    None
                    if contract.counts_from is None
                    else _stored_utc(contract.counts_from)
                )
                stops = (
                    company_midnight(db, tenant_id, contract.ended_on)
                    if status in ENDED and contract.ended_on is not None
                    else None
                )
                gap: list[tuple[datetime, datetime]] = []
                left_out: list[tuple[datetime, datetime]] = []
                found = _next_postpaid(
                    with_line,
                    history,
                    withdrawn,
                    as_of,
                    oldest,
                    paid_until,
                    begins,
                    stops=stops,
                    keep_end=ending,
                    since_from=since_from,
                    unanswered=gap,
                    carried=carried_now(db, tenant_id, history, since_from),
                    too_old=left_out,
                )
                if found is None:
                    if gap:  # it waits for "ask them" or "leave them"
                        why = NotCharged.days_unanswered
                        report.unanswered.append(line_key)
                        busy = busy or ending
                    elif left_out and ending:  # still owed: a person decides
                        why, busy = NotCharged.period_too_old, True
                        report.too_old.append(line_key)
                    continue
                busy = True
                version, index, starts, ends, due, skipped = found
                if skipped:
                    why = NotCharged.period_too_old
                    report.too_old.append(line_key)
                row = SubscriptionLineCharge(
                    period_index=index, starts_at=starts, ends_at=ends, due_at=due
                )
            if contract.planned_step == "end" and contract.planned_on < company_day(
                db, tenant_id, row.starts_at or row.due_at
            ):
                continue  # nothing is asked past the last day
            row.tenant_id = tenant_id
            row.contract_id = contract.id
            row.contract_version_id = version.id
            row.contract_line_key = line_key
            row.number = number
            line = _line(db, tenant_id, version.id, line_key)
            assert line is not None
            row.discounted = _discounted(
                db,
                tenant_id,
                line,
                history,
                company_day(db, tenant_id, row.starts_at or row.due_at),
            )
            if not saving and prepaid:
                # what is read ahead takes a price already announced
                for terms in TERMS_AHEAD:
                    line = terms(db, contract, line, row.due_at)
            bought = None
            if prepaid and withdrawn:
                row.agreed_price = history[-1].agreed_price
            elif prepaid:
                bought = live_period(db, tenant_id, line_key)
                if bought is not None:
                    unfit = (
                        "that period was already charged"
                        if bought.number != number
                        else why_not_kept(db, contract, bought, line)
                    )
                    if unfit is None:
                        row.agreed_price = bought.price
                    else:
                        # before anything is asked, so the money can pay it
                        if saving:
                            release(ctx, bought, "given_back", unfit)
                        bought = None
            never = prepaid and never_stopped_for_money(db, tenant_id, contract.id)
            cadence = _cadence_from(version)
            if (
                prepaid
                and not never
                and prepaid_period_differs(
                    db,
                    tenant_id,
                    billing_account_id,
                    cadence.invoice_interval_unit.value,
                    cadence.invoice_interval_count,
                    as_of,
                )
            ):
                # the price of one length of time, the days of another
                why = NotCharged.period_differs
                report.unpriced.append(line_key)
                continue
            if never:
                # it runs on unpaid, so the period keeps its due day
                row.starts_at = due
                row.ends_at = invoice_period(
                    cadence=_cadence_from(version), contract_start=due, index=0
                ).ends_at
            charge = _charge(contract, version, line, row)
            if charge is None:
                why = NotCharged.no_vat_category
                report.unpriced.append(line_key)
                continue
            if (
                prepaid
                and not ahead
                and history
                and not never
                and _before_the_stop(
                    db,
                    tenant_id,
                    contract,
                    history[-1],
                    state,
                    as_of,
                    saving,
                    charge,
                )
            ):
                report.waiting.append(line_key)
                if not held_back:
                    continue
                report.held.append(line_key)
            if charge.price.amount == 0:
                row.free = True
                if prepaid:
                    # no payment starts it: it begins when the last one ended
                    begins = due if history else max(due, as_of)
                    row.starts_at = begins
                    row.ends_at = invoice_period(
                        cadence=_cadence_from(version),
                        contract_start=begins,
                        index=0,
                    ).ends_at
                report.free.append(line_key)
                if bought is not None and saving:
                    release(ctx, bought, "given_back", "the period was free")
            else:
                if bought is not None and saving and bought.state == "held":
                    ahead_paid.append((contract, bought, row, charge))
                else:
                    if bought is not None and saving:
                        # pressed, not paid yet: the price stands, in its turn
                        release(ctx, bought, "used", "")
                    charges.append(charge)
                report.asked.append(line_key)
                report.charges.append((contract.id, charge))
            if not saving and (never or not prepaid or row.free):
                # the run asks one a pass until all are in: a preview, all
                later = _later_due(
                    db,
                    tenant_id,
                    contract,
                    with_line,
                    [*history, row],
                    as_of,
                    (
                        None
                        if prepaid
                        else partial(
                            _next_postpaid,
                            with_line,
                            withdrawn=False,
                            as_of=as_of,
                            oldest=oldest,
                            paid_until=paid_until,
                            begins=begins,
                            stops=stops,
                            keep_end=ending,
                            since_from=since_from,
                            carried=carried_now(db, tenant_id, history, since_from),
                        )
                    ),
                )
                # paid ahead, only the first after a free one waits for money
                if prepaid and not never:
                    later = later[:1]
                report.charges.extend((contract.id, one) for one in later)
            if saving and not (ahead_paid and ahead_paid[-1][2] is row):
                db.add(row)
            # paid or billed is one fact, started another
            if status == "waiting" and not waits and contract.id not in activate:
                activate.append(contract.id)
        if ending and not busy and saving:
            contract.end_owed = False
        # the one-time price goes with the first charge of the service
        if (
            contract.setup_price
            and contract.setup_due is None
            # said at a handover to have been charged elsewhere
            and getattr(contract, "setup_let_go", False) is not True
            # a line has a charge already, or gets one in this pass
            and (
                _charged_lines(db, tenant_id, contract.id)
                or any(of == contract.id for of, _ in report.charges)
            )
            # not for a service sold before charging was switched on
            and versions
            and (
                getattr(contract, "one_time_here", False) is True
                or _stored_utc(versions[0].starts_at) >= since_from
            )
        ):
            if saving:
                db.flush()
            one_time = _setup_charge(db, tenant_id, contract, (as_of, not prepaid))
            if one_time is None:  # no VAT category: said, and still owed
                why = NotCharged.no_vat_category
                if saving and ending:
                    contract.end_owed = True
            else:
                charges.append(one_time)
                report.charges.append((contract.id, one_time))
                if saving:
                    contract.setup_due, contract.setup_dated = as_of, not prepaid
        if saving and contract.not_charged != why:
            contract.not_charged = why
    charges.extend(_asked_again(db, tenant_id, billing_account_id, report, saving))
    charges.extend(_came_back(db, tenant_id, billing_account_id, report, saving))
    report.activates = list(activate)
    if not saving:
        return report
    db.flush()
    # Before money is touched: a service is locked first, money after.
    for contract_id in activate:
        carry_out(
            ctx,
            SubscriptionContract,
            "activate",
            contract_id,
            key=Key("job", f"activate:{contract_id}:{as_of.isoformat()}"),
        )
    # What was paid ahead takes its money first: held until the charge takes it,
    # and still held where the charge can't be made.
    for contract, bought, row, charge in ahead_paid:
        if why := take_paid_ahead(ctx, bought, row, charge, as_of):
            contract.not_charged = why
    # what keeps a service on takes the money first
    charges.sort(key=lambda asked: asked.service_ref is None)
    if charges:
        key = Key("job", f"charges:{billing_account_id}:{as_of.isoformat()}")
        ask_for_charges(ctx, charges, key)
    return report
