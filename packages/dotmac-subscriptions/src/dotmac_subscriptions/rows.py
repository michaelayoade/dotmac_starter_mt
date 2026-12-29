"""What the subscriptions know about their lines and periods: rows, terms and
settings. Nothing here asks, credits or answers money (that is
`charged.charges`); read both through `charges`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.lists import ListContext
from dotmac_kernel.needs import missing, missing_elsewhere
from dotmac_kernel.notice_road import full_days_since
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_subscriptions.cadence import (
    CollectionTiming,
    invoice_period,
)
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import first_charging_from, needs_period, refusals
from dotmac_subscriptions.service import _cadence_from, _stored_utc
from dotmac_subscriptions.settings import (
    COUNT_FROM,
    PAUSE_CHARGED,
    PREPAID_WARN_DAYS,
    RENEWAL_LOOKBACK_DAYS,
)
from dotmac_subscriptions.statuses import (
    ENDED,
    POSTPAID_CHARGED,
    Cause,
    NotCharged,
    PriceSource,
)

SOURCE_SYSTEM = "subscriptions"


SOURCE_KIND = "contract_line"


_MAX_PERIODS = 4096


_BILLED = ("effective", "superseded", "ended")


def _of(version: str) -> tuple[int, int]:
    number, _, again = version.partition(".")
    return int(number), int(again or 0)


#: ``source_code`` of a contract made for one line of something sold; its
#: ``source_id`` is then that line's.
SALE_SOURCE: Final = "subscriptions.subscription"
#: A service loaded when the company moved in: no sale, order or visit made it.
RUNNING_SOURCE: Final = "subscriptions.carried_in"


def _sale_line(contract: SubscriptionContract) -> UUID | None:
    """The sold line whose order's money pays this contract's first bill."""
    return contract.source_id if contract.source_code == SALE_SOURCE else None


#: The one-time price's charge: (contract, this).
SETUP: Final = "setup"


PAID_DAYS_MOVED_EVENT: Final = "subscriptions.subscription.paid_days_moved"


UNPAID_PERIOD_EVENT: Final = "subscriptions.subscription.unpaid_period"
ONE_TIME_EVENT: Final = "subscriptions.subscription.one_time_price"
NOTHING_MORE_EVENT: Final = "subscriptions.subscription.nothing_more_billed"


BOUNCE_DEALT_EVENT: Final = "subscriptions.subscription.bounce_dealt"


STOP_UNREACHED_EVENT: Final = "subscriptions.subscription.stop_unreached"


@dataclass(frozen=True, slots=True)
class _Free:
    """A period whose price was nothing stands as a paid one."""

    starts_at: datetime
    ends_at: datetime
    state: str = "paid"


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def _versions(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> list[SubscriptionContractVersion]:
    return list(
        db.scalars(
            select(SubscriptionContractVersion)
            .where(
                SubscriptionContractVersion.tenant_id == tenant_id,
                SubscriptionContractVersion.contract_id == contract_id,
                SubscriptionContractVersion.state.in_(_BILLED),
            )
            .order_by(SubscriptionContractVersion.version)
        )
    )


def _line(
    db: Session, tenant_id: UUID, version_id: UUID, line_key: UUID
) -> SubscriptionContractLine | None:
    """The line that holds on these terms."""
    line = _line_written(db, tenant_id, version_id, line_key)
    return None if line is None else held_instead(db, tenant_id, line)


def _line_written(
    db: Session, tenant_id: UUID, version_id: UUID, line_key: UUID
) -> SubscriptionContractLine | None:
    return db.scalars(
        select(SubscriptionContractLine).where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version_id,
            SubscriptionContractLine.contract_line_key == line_key,
        )
    ).one_or_none()


class _Held:
    """The line before an upgrade that was never paid, standing on later terms:
    its plan and agreed price, the quantity those terms say."""

    def __init__(self, before: Any, written: Any) -> None:
        self._before = before
        self.quantity = written.quantity
        self.contract_version_id = written.contract_version_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._before, name)


def held_instead(db: Session, tenant_id: UUID, line: Any) -> Any:
    """The one answer to "which line holds". An upgrade that lapsed because its
    difference was not paid was never bought: terms from it on that still name
    its plan read as the line before it. A later change of the line counts from
    its own day. Every reader of what a service is charged, how fast it is and
    what it can change to asks here."""
    changes = db.scalars(
        select(SubscriptionPlanChange)
        .where(
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.contract_line_key == line.contract_line_key,
            SubscriptionPlanChange.state.in_(("applied", "lapsed")),
        )
        .order_by(SubscriptionPlanChange.changed_at)
    ).all()
    lapsed = [
        change
        for change in changes
        if change.state == "lapsed"
        and change.back_on is not None  # not one that only waited for its money
        and change.offer_version_id == line.offer_version_id
    ]
    if not lapsed:
        return line
    terms = db.get(SubscriptionContractVersion, line.contract_version_id)
    assert terms is not None
    starts = _stored_utc(terms.starts_at)
    for change in reversed(lapsed):
        if starts < _stored_utc(change.starts_at) or any(
            later.state == "applied"
            and _stored_utc(later.changed_at) > _stored_utc(change.changed_at)
            and _stored_utc(later.starts_at) <= starts
            for later in changes
        ):
            continue
        versions = _versions(db, tenant_id, change.contract_id)
        before = _in_force(versions, _stored_utc(change.changed_at))
        old = (
            None
            if before is None
            else _line_written(db, tenant_id, before.id, line.contract_line_key)
        )
        if line.price_source == PriceSource.agreed:
            upgraded = _in_force(versions, _stored_utc(change.starts_at))
            own = (
                None
                if upgraded is None
                else _line_written(db, tenant_id, upgraded.id, line.contract_line_key)
            )
            # a price a person agreed since never moves (D-933)
            if own is None or line.unit_price != own.unit_price:
                return line
        if old is not None:
            return _Held(old, line)
    return line


def past_the_stop(db: Session, tenant_id: UUID, change: Any, now: datetime) -> bool:
    """Whether the day for paying a bounced difference is gone. Asked under the
    account's lock, so that a top-up that arrives before the run cannot still
    take it."""
    if change.state != "applied" or change.back_on is None:
        return False
    if _stored_utc(change.period_ends_at) <= now:
        return True
    if company_day(db, tenant_id, now) < change.back_on:
        return False
    days = max(int(str(_setting(db, tenant_id, PREPAID_WARN_DAYS) or 0)), 1)
    told = change.back_told_at
    return told is not None and full_days_since(_stored_utc(told), days, now)


def _in_force(
    versions: list[SubscriptionContractVersion], moment: datetime
) -> SubscriptionContractVersion | None:
    """The version whose terms hold at ``moment``. Terms replaced within their
    first second never ran: what replaced them holds from their start. (Terms
    written ahead can only be written again from a second after their start.)"""
    for version in reversed(versions):
        starts = _stored_utc(version.starts_at)
        ends = None if version.ends_at is None else _stored_utc(version.ends_at)
        if starts <= moment and (ends is None or ends > moment):
            if ends is not None and ends - starts <= timedelta(seconds=1):
                after = next(
                    (v for v in versions if _stored_utc(v.starts_at) == ends), None
                )
                if after is not None:
                    return _in_force(versions, ends)
            return version
    return None


#: ``(db, contract, line, begins) -> line``: the terms a period read ahead will
#: have where they differ from the written ones. Bound by `renewal_reads`.
TERMS_AHEAD: list[Callable[..., Any]] = []


def live_period(
    db: Session, tenant_id: UUID, line_key: UUID, *, lock: bool = False
) -> SubscriptionNextPeriod | None:
    """The next period of this line that is waiting for money or held."""
    query = select(SubscriptionNextPeriod).where(
        SubscriptionNextPeriod.tenant_id == tenant_id,
        SubscriptionNextPeriod.line_key == line_key,
        SubscriptionNextPeriod.state.in_(("waiting", "held")),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalars(query).one_or_none()


def _first_total(
    db: Session,
    tenant_id: UUID,
    change: Any,
    state: Any,
    difference: Decimal,
) -> Decimal:
    """What the first invoice of a difference asked: the difference of a whole
    period over the paid days it was for, as `_part_asked` counts them."""
    starts = getattr(state, "starts_at", None) or change.period_starts_at
    begins, ends = change.period_starts_at, change.period_ends_at
    if starts is None or begins is None or ends is None:
        return difference

    def days(a: datetime, b: datetime) -> int:
        first = company_day(db, tenant_id, _stored_utc(a))
        return (company_day(db, tenant_id, _stored_utc(b)) - first).days

    period, paid = days(begins, ends), days(starts, ends)
    if period <= 0 or paid <= 0:
        return difference
    cents = Decimal(1).scaleb(int(difference.as_tuple().exponent))
    return (difference * min(paid, period) / period).quantize(cents, ROUND_HALF_UP)


def _unbooked(ctx: ListContext, change_id: UUID) -> SubscriptionPlanChange | None:
    """The change, locked, while its booking is still to be made."""
    change = ctx.db.scalar(
        select(SubscriptionPlanChange)
        .where(
            SubscriptionPlanChange.tenant_id == ctx.tenant_id,
            SubscriptionPlanChange.id == change_id,
        )
        .with_for_update()
    )
    if change is None or change.booked or change.paid_number is None:
        return None
    return change


def changes_to_book(db: Session, tenant_id: UUID, since: datetime) -> list[UUID]:
    return list(
        db.scalars(
            select(SubscriptionPlanChange.id)
            .join(
                SubscriptionContract,
                SubscriptionContract.id == SubscriptionPlanChange.contract_id,
            )
            .where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.booked.is_(False),
                SubscriptionPlanChange.changed_at >= since,
                SubscriptionContract.charged_elsewhere.is_(False),
            )
            .order_by(SubscriptionPlanChange.changed_at)
        )
    )


def _amount(entry: str) -> Decimal:
    """An entry of "asked again": the amount, after ``v<version>:`` where it is
    there because that version's invoice was voided."""
    return Decimal(entry.rpartition(":")[2])


def _kind(version: str) -> str:
    """What a charge of ours is, whichever time it is asked: "0" (a plan's
    difference), "setup", or a period's number."""
    return version.partition(".")[0]


def _used_part(
    db: Session, tenant_id: UUID, contract: Any, version: Any, asked: Any
) -> datetime | None:
    """Where the voided invoice stopped, if it was for the last part of an ended
    service; None: the whole period."""
    if str(contract.status) not in ENDED or contract.ended_on is None:
        return None
    ends = _stored_utc(asked.ends_at)
    whole = invoice_period(
        cadence=_cadence_from(version),
        contract_start=_stored_utc(asked.starts_at),
        index=0,
    ).ends_at
    if ends >= whole or ends > company_midnight(db, tenant_id, contract.ended_on):
        return None
    return ends


def _newest(db: Session, tenant_id: UUID, asked: Any) -> bool:
    later = db.scalar(
        select(SubscriptionLineCharge.id)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == asked.contract_line_key,
            SubscriptionLineCharge.number > asked.number,
        )
        .limit(1)
    )
    return later is None


def elsewhere(contract: Any) -> bool:
    """Whether another system charges this service."""
    return getattr(contract, "charged_elsewhere", False) is True


def nothing_to_say(contract: Any) -> NotCharged | None:
    """Why nothing is asked once a hold is over: only that another system
    charges it, where one does."""
    return NotCharged.charged_elsewhere if elsewhere(contract) else None


def _never_ran(contract: Any) -> bool:
    """Sold to start when installed, and never started."""
    return contract.count_rule is not None and contract.started_on is None


def _waiting_to_be_asked(tenant_id: UUID) -> Any:
    """The services with a voided period somebody said to bill again."""
    return select(SubscriptionLineCharge.contract_id).where(
        SubscriptionLineCharge.tenant_id == tenant_id,
        SubscriptionLineCharge.ask_again.is_(True),
    )


def _pause_charged(db: Session, tenant_id: UUID) -> bool:
    return bool(_setting(db, tenant_id, PAUSE_CHARGED))


#: The codes of the plans that start when installed; whoever installs says them.
InstalledPlans = Callable[[Session, UUID], "frozenset[str]"]


_INSTALLED: list[InstalledPlans] = []


def bind_installed_plans(port: InstalledPlans | None) -> None:
    _INSTALLED[:] = [] if port is None else [port]


def installed_plans_bound() -> bool:
    return bool(_INSTALLED)


def _listed(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    """Whether the plan of the subscription is one that starts when installed."""
    codes = _INSTALLED[0](db, tenant_id) if _INSTALLED else frozenset()
    if not codes:
        return False
    found = db.scalar(
        select(Offer.id)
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
            Offer.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            Offer.code.in_(codes),
        )
        .limit(1)
    )
    return found is not None


def count_rule_for(db: Session, tenant_id: UUID, contract_id: UUID) -> str | None:
    """What a new subscription keeps about how it starts; the list and the
    setting are read once, at its sale."""
    if not _listed(db, tenant_id, contract_id):
        return None
    return str(_setting(db, tenant_id, COUNT_FROM))


def company_midnight(db: Session, tenant_id: UUID, day: date) -> datetime:
    zone = load_display(db, tenant_id).timezone
    return datetime.combine(day, time(), zone).astimezone(UTC)


def counting_start(contract: Any, version: Any) -> datetime:
    """Where the periods of these terms count from."""
    start = _stored_utc(version.starts_at)
    held = contract.counts_from
    return start if held is None else max(start, _stored_utc(held))


def _charged_lines(db: Session, tenant_id: UUID, contract_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(SubscriptionLineCharge.contract_line_key)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id == contract_id,
            )
            .distinct()
        )
    )


def _cannot_start(ctx: ListContext, contract: SubscriptionContract) -> bool:
    """Something "activate" needs is missing: the step would raise."""
    action = f"{SubscriptionContract.__kind__.code}.activate"
    return bool(
        missing(ctx, SubscriptionContract, contract, "activate")
        or missing_elsewhere(ctx, SubscriptionContract, contract, action)
    )


#: ``tell(db, tenant_id, contract, row, stops_on, now)``: tells the customer that
#: money went back and when the service stops, once; answers when the message was
#: handed over, None while it was not. Bound where the notices are composed.
_BOUNCE_WARNING: list[Callable[..., datetime | None]] = []
#: Its answer where nobody could be reached for the set days: the stop goes on.
NOBODY_REACHED: Final = datetime.max.replace(tzinfo=UTC)


def bind_bounce_warning(tell: Callable[..., datetime | None]) -> None:
    _BOUNCE_WARNING[:] = [tell]


def newest_of_its_line() -> Any:
    """A bounced period counts only until a later one of its line is asked."""
    later = aliased(SubscriptionLineCharge)
    return ~(
        select(later.number)
        .where(
            later.tenant_id == SubscriptionLineCharge.tenant_id,
            later.contract_line_key == SubscriptionLineCharge.contract_line_key,
            later.number > SubscriptionLineCharge.number,
        )
        .exists()
    )


def _chargeable(tenant_id: UUID, since: date, paused_too: bool) -> Any:
    """Running services, and ended ones whose last period may still be owed;
    a customer's own pause where it is charged."""
    paused = and_(
        SubscriptionContract.status == "paused",
        SubscriptionContract.causes == Cause.holiday.value,
    )
    return and_(
        SubscriptionContract.tenant_id == tenant_id,
        SubscriptionContract.charged_elsewhere.is_(False),
        or_(
            *((paused,) if paused_too else ()),
            SubscriptionContract.status.in_(POSTPAID_CHARGED),
            and_(
                SubscriptionContract.status.in_(ENDED),
                SubscriptionContract.nothing_more_at.is_(None),
                or_(
                    SubscriptionContract.ended_on >= since,
                    # its last part is asked however long it had to wait
                    SubscriptionContract.end_owed.is_(True),
                ),
            ),
        ),
    )


def _since(db: Session, tenant_id: UUID, as_of: datetime) -> datetime:
    lookback = int(str(_setting(db, tenant_id, RENEWAL_LOOKBACK_DAYS)))
    return as_of - timedelta(days=lookback)


def due_to_start_elsewhere(db: Session, tenant_id: UUID, now: datetime) -> list[UUID]:
    """Services charged elsewhere that wait for their start day and have reached
    it. Where money is charged here the first invoice starts them; here nothing
    does. One that starts when installed waits for that."""
    first = aliased(SubscriptionContractVersion)
    return list(
        db.scalars(
            select(SubscriptionContract.id)
            .join(first, first.contract_id == SubscriptionContract.id)
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.charged_elsewhere.is_(True),
                SubscriptionContract.status == "waiting",
                SubscriptionContract.count_rule.is_(None),
                SubscriptionContract.held_for_payment.is_(False),
                first.tenant_id == tenant_id,
                first.state == "effective",
                first.starts_at <= now,
            )
            .distinct()
        )
    )


def accounts_to_charge(db: Session, tenant_id: UUID) -> list[UUID]:
    since = company_day(db, tenant_id, _since(db, tenant_id, datetime.now(UTC)))
    return [
        account
        for account in db.scalars(
            select(SubscriptionContract.billing_account_id)
            .where(
                or_(
                    _chargeable(tenant_id, since, _pause_charged(db, tenant_id)),
                    and_(
                        SubscriptionContract.tenant_id == tenant_id,
                        SubscriptionContract.id.in_(_waiting_to_be_asked(tenant_id)),
                        SubscriptionContract.charged_elsewhere.is_(False),
                    ),
                ),
                SubscriptionContract.billing_account_id.is_not(None),
            )
            .distinct()
            .order_by(SubscriptionContract.billing_account_id)
        )
        if account is not None
    ]


def mark_without_account(db: Session, tenant_id: UUID) -> None:
    """Running services with no billing account say so on their list."""
    for contract in db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id.is_(None),
            SubscriptionContract.status.in_(POSTPAID_CHARGED),
            SubscriptionContract.charged_elsewhere.is_(False),
        )
    ):
        contract.not_charged = NotCharged.no_billing_account
    db.flush()


def _asked(
    db: Session, tenant_id: UUID, line_key: UUID
) -> list[SubscriptionLineCharge]:
    return list(
        db.scalars(
            select(SubscriptionLineCharge)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_line_key == line_key,
            )
            .order_by(SubscriptionLineCharge.number)
        )
    )


def said_row(row: Any) -> bool:
    """A handover wrote it: charged elsewhere up to where it starts."""
    return getattr(row, "elsewhere_periods", None) is not None


def carried_line(history: list[Any]) -> bool:
    """The line was loaded when the company moved in, and nobody has said
    another day since: nothing from that day on is left out."""
    said = next((row for row in reversed(history) if said_row(row)), None)
    return said is not None and getattr(said, "carried_in", False) is True


def carried_now(
    db: Session, tenant_id: UUID, history: list[Any], since_from: datetime | None
) -> bool:
    """A carried-in line under the first switch: the one that runs from the
    earliest day charging ever ran from, or the one being previewed before there
    was any. After a later switch it is a line like any other."""
    if since_from is None or not carried_line(history):
        return False
    first = first_charging_from(db, tenant_id)
    return first is None or company_midnight(db, tenant_id, first) == since_from


def paid_ahead_row(db: Session, tenant_id: UUID, contract: Any, row: Any) -> bool:
    """Whether the newest row of a line is one of money paid ahead. A said day is
    one only where the account pays ahead: billed after use it has no period
    number either, and nobody has paid anything here."""
    if row.period_index is not None:
        return False
    if not said_row(row):
        return True
    if contract.billing_account_id is None:
        return False
    try:
        return not needs_period(
            db, tenant_id, contract.billing_account_id, datetime.now(UTC)
        )
    except refusals():
        return False


def _next_postpaid(
    versions: list[SubscriptionContractVersion],
    history: list[SubscriptionLineCharge],
    withdrawn: bool,
    as_of: datetime,
    oldest: datetime,
    paid_until: datetime | None,
    begins: datetime | None = None,
    stops: datetime | None = None,
    keep_end: bool = False,
    since_from: datetime | None = None,
    unanswered: list[tuple[datetime, datetime]] | None = None,
    carried: bool = False,
    too_old: list[tuple[datetime, datetime]] | None = None,
) -> tuple[SubscriptionContractVersion, int, datetime, datetime, datetime, bool] | None:
    """(version, period, start, end, due, a period was too old). While the newest
    row is a said day, no period is left out without an answer: where one would
    be, nothing is found and ``unanswered`` gets its days. ``too_old`` gets the
    days of every period left out as older than a run looks back, also where
    nothing newer is found."""
    charged = {(row.contract_version_id, row.period_index) for row in history}
    if withdrawn and history:  # the same period again, under the next number
        last = history[-1]
        charged.discard((last.contract_version_id, last.period_index))
    skipped = False
    said = history[-1] if history and said_row(history[-1]) else None
    # "ask them": what begins from that day up to the answer (or the switch's day
    # then, if later) is asked, whatever the switch's day and however old
    asked = next(
        (
            row
            for row in reversed(history)
            if getattr(row, "gap_asked_until", None) is not None
        ),
        None,
    )
    for version in versions:
        cadence = _cadence_from(version)
        start = _stored_utc(version.starts_at)
        if begins is not None and start < begins:
            start = begins
        ends = None if version.ends_at is None else _stored_utc(version.ends_at)
        # nothing is billed past the day the service ended, also where terms
        # written for later left these to run on
        if stops is not None and (ends is None or ends > stops):
            ends = stops
        for index in range(_MAX_PERIODS):
            period = invoice_period(cadence=cadence, contract_start=start, index=index)
            if ends is not None and period.starts_at >= ends:
                break
            until = period.ends_at
            if cadence.collection_timing is CollectionTiming.advance:
                due = period.starts_at
            else:
                if ends is not None and ends < until:
                    until = ends  # the last period, up to the end
                due = until
            if due > as_of:
                break
            if (version.id, index) in charged:
                continue
            begin = period.starts_at
            if paid_until is not None and begin < paid_until:
                if until <= paid_until:
                    continue
                begin = paid_until  # the days after the paid time are owed
            lifted = carried or (
                asked is not None
                and _stored_utc(asked.starts_at)
                <= begin
                < _stored_utc(asked.gap_asked_until)
            )
            if since_from is not None and begin < since_from and not lifted:
                if said is not None:
                    if unanswered is not None:
                        unanswered.append((begin, until))
                    return None
                continue  # before charging was switched on: never asked
            last_part = keep_end and stops is not None and period.ends_at >= stops
            if due < oldest and not (last_part or lifted):
                if said is not None:
                    if unanswered is not None:
                        unanswered.append((begin, until))
                    return None
                skipped = True
                if too_old is not None:
                    too_old.append((begin, until))
                continue
            return version, index, begin, until, due, skipped
    return None


def _never_came_in(state: Any) -> bool:
    """Money that went back before it paid a day, or a day a person said to bill
    from: paid until the period's own start, so nothing is given."""
    starts = getattr(state, "starts_at", None)
    return (
        getattr(state, "state", None) in ("taken_back", "paid")
        and starts is not None
        and state.ends_at is not None
        and state.ends_at <= starts
    )


VOIDED_UNANSWERED: Final = (
    "The invoice was voided and nobody said whether to bill the period again"
)


def _voided_unanswered(state: Any) -> bool:
    """No answer means not paid and not billed again."""
    return (
        getattr(state, "state", None) == "withdrawn"
        and getattr(state, "invoice_id", None) is not None
    )


def _leave_voided(row: Any) -> None:
    if not row.credit_left:
        row.credit_left = True
        row.credit_at = datetime.now(UTC)
        row.credit_by, row.credit_why = None, VOIDED_UNANSWERED


def _for_a_person(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    row: Any,
    state: Any,
    prepaid: bool,
) -> bool:
    """A period credited in full is dealt with: the next is due where it is
    paid until, its end after a credit note, or where billing says the used days
    are settled. Left to a person only where it was cut and no such day is said,
    on an account billed after use or a service never stopped for money."""
    if state.state != "taken_back" or row.period_index is not None:
        return False
    if getattr(state, "settled_until", None) is not None:
        return False
    if (
        row.ends_at is not None
        and state.ends_at is not None
        and state.ends_at >= _stored_utc(row.ends_at)
    ):
        return False  # given whole: the next is due after it
    return not prepaid or never_stopped_for_money(db, tenant_id, contract_id)


def _goes_on_from(state: Any, moved_days: int) -> datetime:
    """Where the next period begins: after what is still paid, and never before
    the day up to which the used days are settled."""
    paid = state.ends_at + timedelta(days=moved_days)
    settled = getattr(state, "settled_until", None)
    return paid if settled is None else max(paid, settled)


def _credited_newest(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    row: Any,
    state: Any,
    prepaid: bool,
    saving: bool,
) -> bool:
    """``_for_a_person``, and who credited the period kept on its line."""
    left = _for_a_person(db, tenant_id, contract_id, row, state, prepaid)
    if saving and state.state == "taken_back":
        if row.credit_at is None:
            row.credit_at = state.credited_at or datetime.now(UTC)
            row.credit_by = state.credited_by
            row.credit_why = (state.credited_why or "")[:400]
        row.credit_left = left
    return left


def _ended_of(tenant_id: UUID, billing_account_id: UUID) -> Any:
    return (
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.billing_account_id == billing_account_id,
            SubscriptionContract.status.in_(ENDED),
            SubscriptionContract.charged_elsewhere.is_(False),
            SubscriptionContract.nothing_more_at.is_(None),
        )
        .order_by(SubscriptionContract.id)
    )


def hold_ended(db: Session, tenant_id: UUID, billing_account_id: UUID) -> None:
    """Lock the ended services of an account, as a final bill will."""
    db.scalars(_ended_of(tenant_id, billing_account_id).with_for_update()).all()
