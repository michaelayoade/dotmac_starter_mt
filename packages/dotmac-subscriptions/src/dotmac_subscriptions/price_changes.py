"""A new price of a plan for those who have it already.

Who gets it is shown and confirmed when the price is put on sale: one row for
each service line. A row is applied on the day a period of the service starts,
checked again then, never for a period already asked. A rise waits until the
customer has been told and the days of notice have passed since."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.actions import _registry, _timer
from dotmac_subscriptions.cadence import invoice_period
from dotmac_subscriptions.charges import _asked, company_midnight, line_state
from dotmac_subscriptions.commands import RecordSubscriptionContractVersionCommand
from dotmac_subscriptions.contract_end import contract_last_day
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    OfferVersionPrice,
    PriceChange,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.rows import paid_ahead_row
from dotmac_subscriptions.service import (
    _cadence_from,
    _stored_utc,
    line_input,
    record_contract_version,
)
from dotmac_subscriptions.settings import (
    PRICE_CARRIED_AGREED,
    PRICE_CONTRACT_HOLDS,
    PRICE_NOTICE_DAYS,
    PRICE_TELL_LOWER,
)
from dotmac_subscriptions.statuses import ENDED, PriceSource
from dotmac_subscriptions.values import ExactAmount

PLANNED: Final = "planned"
APPLIED: Final = "applied"
WITHDRAWN: Final = "withdrawn"

_SPEEDS = ("down_kbps", "up_kbps", "committed_down_kbps", "committed_up_kbps")
_MAX_PERIODS = 1200

#: ``say(db, row, what)`` with "new", "moved" or "off"; ``heard(db, row)``:
#: the day the customer had the message. Bound where the notices module is composed.
_SAY: list[Callable[[Session, Any, str], None]] = []
_HEARD: list[Callable[[Session, Any], date | None]] = []


def bind_price_messages(
    say: Callable[[Session, Any, str], None],
    heard: Callable[[Session, Any], date | None],
) -> None:
    _SAY[:], _HEARD[:] = [say], [heard]


def _say(db: Session, row: PriceChange, what: str) -> None:
    for say in _SAY:
        say(db, row, what)


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


@dataclass(frozen=True, slots=True)
class Terms:
    """The price about to be put on sale."""

    amount: Decimal
    currency: str
    scale: int
    speeds: tuple[int | None, ...]
    tax_category: str
    on_sale_from: date


@dataclass(frozen=True, slots=True)
class Move:
    """One line of a running service: what it would get, or why it stays."""

    contract: SubscriptionContract
    line: SubscriptionContractLine
    new_discount: Decimal
    not_before: date
    #: The first day of a period on or after ``not_before``, where it is known.
    from_day: date
    why: str


def net(price: Decimal, quantity: Decimal, discount: Decimal) -> Decimal:
    return price * quantity - discount


def discount_at(line: Any, amount: Decimal, scale: int) -> Decimal:
    """A discount said in percent is worked out again; a fixed one stays."""
    if line.discount_percent is None:
        return Decimal(line.discount_amount)
    share = amount * line.quantity * line.discount_percent / 100
    return share.quantize(Decimal(1).scaleb(-scale), ROUND_HALF_UP)


def asked_until(db: Session, tenant_id: UUID, version_id: UUID) -> datetime | None:
    """The end of the last period asked for any line of the service."""
    keys = db.scalars(
        select(SubscriptionContractLine.contract_line_key).where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == version_id,
        )
    )
    ends = []
    for key in keys:
        history = _asked(db, tenant_id, key)
        if history and history[-1].ends_at is not None:
            ends.append(_stored_utc(history[-1].ends_at))
    return max(ends, default=None)


def boundary(
    db: Session,
    contract: SubscriptionContract,
    version: SubscriptionContractVersion,
    line_key: UUID,
    floor: date,
) -> datetime | None:
    """The first start of a period on or after ``floor``; None: not known yet
    (paid in advance, and the period asked is not paid). Periods counted by number
    also start after every period already asked of the service: new terms count
    them again. Paid in advance, a line's periods follow its own history only."""
    tenant_id = contract.tenant_id
    earliest = company_midnight(db, tenant_id, floor)
    opened = _stored_utc(version.starts_at)
    history = _asked(db, tenant_id, line_key)
    if history and paid_ahead_row(db, tenant_id, contract, history[-1]):
        state = line_state(db, tenant_id, history[-1])
        if state is None or state.ends_at is None:
            return None
        begins = state.ends_at + timedelta(days=history[-1].moved_days)
        return begins if begins >= earliest and begins > opened else None
    start = opened
    if contract.counts_from is not None:
        start = max(start, _stored_utc(contract.counts_from))
    cadence = _cadence_from(version)
    asked = asked_until(db, tenant_id, version.id)
    if asked is not None:  # a period asked is never asked again at a new price
        earliest = max(earliest, asked)
    for index in range(_MAX_PERIODS):
        period = invoice_period(cadence=cadence, contract_start=start, index=index)
        if period.starts_at >= earliest and period.starts_at > opened:
            return period.starts_at
    return None


def _open(db: Session, contract: SubscriptionContract, *states: str) -> str:
    """What is only planned for the service; "": nothing."""
    if contract.planned_step == "end":
        return "it is set to end"
    return _change_open(db, contract, *states)


def _change_open(db: Session, contract: SubscriptionContract, *states: str) -> str:
    """A change of plan in one of ``states``; "": none."""
    if db.scalar(
        select(SubscriptionPlanChange.id)
        .where(
            SubscriptionPlanChange.tenant_id == contract.tenant_id,
            SubscriptionPlanChange.contract_id == contract.id,
            SubscriptionPlanChange.state.in_(states),
        )
        .limit(1)
    ):
        return "a change of plan is open"
    return ""


def _held(db: Session, contract: SubscriptionContract, from_day: date) -> str:
    """The signed contract that holds the price; "": none."""
    tenant_id = contract.tenant_id
    if _setting(db, tenant_id, PRICE_CONTRACT_HOLDS):
        last = contract_last_day(db, tenant_id, contract.id, from_day)
        if last is not None and last >= from_day:
            return f"under contract until {last:%d %B %Y}"
    return ""


def protected(db: Session, tenant_id: UUID, line: Any) -> str:
    """Why the price of ``line`` never moves with the plan's; "": it may. Asked
    when a new price is planned and again when it is applied."""
    if line.price_source == PriceSource.agreed:
        return "keeps their agreed price"
    if line.price_source == PriceSource.carried_over and bool(
        _setting(db, tenant_id, PRICE_CARRIED_AGREED)
    ):
        return "keeps their carried-over price"
    return ""


def moves(
    db: Session,
    tenant_id: UUID,
    plan: Offer,
    terms: Terms,
    now: datetime,
    *,
    lock: bool = False,
) -> list[Move]:
    """Every running line on an earlier version of the plan."""
    today = company_day(db, tenant_id, now)
    notice = int(str(_setting(db, tenant_id, PRICE_NOTICE_DAYS)))
    query = (
        select(
            SubscriptionContract,
            SubscriptionContractVersion,
            SubscriptionContractLine,
            OfferVersion,
        )
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.contract_id == SubscriptionContract.id,
        )
        .join(
            SubscriptionContractLine,
            SubscriptionContractLine.contract_version_id
            == SubscriptionContractVersion.id,
        )
        .join(
            OfferVersion, OfferVersion.id == SubscriptionContractLine.offer_version_id
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.status.not_in(ENDED),
            SubscriptionContractVersion.state == "effective",
            OfferVersion.offer_id == plan.id,
        )
        .order_by(SubscriptionContract.service_number, SubscriptionContract.id)
    )
    if lock:
        query = query.with_for_update(of=SubscriptionContract)
    found = []
    for contract, version, line, old in db.execute(query).all():
        new_discount = discount_at(line, terms.amount, terms.scale)
        rise = net(terms.amount, line.quantity, new_discount) > net(
            line.unit_price, line.quantity, line.discount_amount
        )
        held = [getattr(old, name) for name in _SPEEDS]
        not_before = max(
            terms.on_sale_from, today + timedelta(days=notice if rise else 0)
        )
        why = protected(db, tenant_id, line)
        if why:
            pass
        elif line.currency != terms.currency:
            why = "priced in another currency"
        elif terms.tax_category and terms.tax_category != line.tax_category:
            why = "the VAT category differs"
        elif any(
            was is not None and (will is None or will < was)
            for was, will in zip(held, terms.speeds, strict=True)
        ):
            why = "the new speeds are lower"
        elif new_discount > terms.amount * line.quantity:
            why = "their discount is larger than the new price"
        elif line.unit_price == terms.amount and tuple(held) == terms.speeds:
            why = "nothing changes for them"
        else:
            # a planned end makes the row all the same: it waits, as applying
            # does, and counts if the end is taken back
            why = _change_open(db, contract, "waiting", "lapsed") or _held(
                db, contract, not_before
            )
        begins = (
            None
            if why
            else boundary(db, contract, version, line.contract_line_key, not_before)
        )
        found.append(
            Move(
                contract,
                line,
                new_discount,
                not_before,
                not_before if begins is None else company_day(db, tenant_id, begins),
                why,
            )
        )
    return found


def _planned(tenant_id: UUID, *where: Any) -> Any:
    return select(PriceChange).where(
        PriceChange.tenant_id == tenant_id, PriceChange.state == PLANNED, *where
    )


def withdraw(db: Session, row: PriceChange, why: str, *, say: bool = True) -> None:
    """The new price does not come; somebody told of it is told that."""
    row.state, row.why = WITHDRAWN, why[:200]
    if say and row.said_day is not None:
        _say(db, row, "off")


def withdraw_plan(db: Session, tenant_id: UUID, plan_id: UUID) -> None:
    query = _planned(tenant_id, PriceChange.plan_id == plan_id).with_for_update()
    for row in db.scalars(query).all():
        withdraw(db, row, "taken back")
    db.flush()


def save(
    db: Session,
    tenant_id: UUID,
    plan: Offer,
    version: OfferVersion,
    found: list[Move],
    terms: Terms,
) -> None:
    """The confirmed rows. Earlier ones not yet applied are replaced."""
    coming = {
        (move.contract.id, move.line.contract_line_key)
        for move in found
        if not move.why
    }
    earlier = _planned(tenant_id, PriceChange.plan_id == plan.id).with_for_update()
    for row in db.scalars(earlier).all():
        replaced = (row.contract_id, row.line_key) in coming
        withdraw(db, row, "replaced by a newer price", say=not replaced)
    db.flush()
    for move in found:
        if move.why:
            continue
        line = move.line
        rise = net(terms.amount, line.quantity, move.new_discount) > net(
            line.unit_price, line.quantity, line.discount_amount
        )
        tell = rise or bool(_setting(db, tenant_id, PRICE_TELL_LOWER))
        row = PriceChange(
            id=uuid4(),
            tenant_id=tenant_id,
            contract_id=move.contract.id,
            plan_id=plan.id,
            line_key=line.contract_line_key,
            old_version_id=line.offer_version_id,
            new_version_id=version.id,
            currency=terms.currency,
            old_price=line.unit_price,
            new_price=terms.amount,
            quantity=line.quantity,
            discount_amount=line.discount_amount,
            new_discount=move.new_discount,
            not_before=move.not_before,
            said_day=move.from_day if tell else None,
            state=PLANNED,
        )
        db.add(row)
        db.flush()
        if tell:
            _say(db, row, "new")


def _write(
    db: Session,
    current: SubscriptionContractVersion,
    due: list[PriceChange],
    starts_at: datetime,
    now: datetime,
) -> None:
    """New terms from ``starts_at``: the lines due at their new price."""
    tenant_id = current.tenant_id
    lines = db.scalars(
        select(SubscriptionContractLine).where(
            SubscriptionContractLine.tenant_id == tenant_id,
            SubscriptionContractLine.contract_version_id == current.id,
        )
    ).all()
    changed = {row.line_key: row for row in due}
    inputs = []
    for line in lines:
        row = changed.get(line.contract_line_key)
        if row is None:
            inputs.append(line_input(line))
            continue
        version = db.get(OfferVersion, row.new_version_id)
        price = db.scalars(
            select(OfferVersionPrice).where(
                OfferVersionPrice.tenant_id == tenant_id,
                OfferVersionPrice.offer_version_id == row.new_version_id,
                OfferVersionPrice.currency == row.currency,
            )
        ).one()
        assert version is not None
        inputs.append(
            line_input(
                line,
                unit_price=ExactAmount(price.amount, price.currency, price.scale),
                offer_version_id=version.id,
                offer_version=version.version,
                price_key=price.price_key,
                discount_amount=row.new_discount,
            )
        )
    declared = current.declared_ends_at
    record_contract_version(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(tenant_id),
            contract_id=current.contract_id,
            source_code=current.source_code,
            source_id=current.source_id,
            source_version=current.source_version + 1,
            starts_at=starts_at,
            ends_at=None if declared is None else _stored_utc(declared),
            currency=current.currency,
            cadence=_cadence_from(current),
            lines=tuple(inputs),
            actor="price change",
            reason="the plan's new price",
            recorded_at=now,
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=f"price:{due[0].id}",
        ),
        registry=_registry(),
        timer=_timer(),
    )


def contracts_waiting(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(PriceChange.contract_id)
            .where(PriceChange.tenant_id == tenant_id, PriceChange.state == PLANNED)
            .distinct()
        )
    )


def matches(line: Any, row: PriceChange) -> bool:
    """The terms the change was planned on still stand."""
    return not (
        line is None
        or line.offer_version_id != row.old_version_id
        or line.unit_price != row.old_price
        or line.quantity != row.quantity
        or line.discount_amount != row.discount_amount
    )


def _rise(row: PriceChange) -> bool:
    return net(row.new_price, row.quantity, row.new_discount) > net(
        row.old_price, row.quantity, row.discount_amount
    )


def told_day(db: Session, row: PriceChange) -> date | None:
    """The day the customer had the message; None: not yet."""
    if row.told_on is not None:
        return row.told_on
    days = [day for heard in _HEARD if (day := heard(db, row))]
    return min(days) if days else None


def floor_of(row: PriceChange, told: date | None, notice: int) -> date:
    """The first day the new price may begin."""
    if _rise(row) and told is not None:
        return max(row.not_before, told + timedelta(days=notice))
    return row.not_before


def takes(
    db: Session,
    contract: SubscriptionContract,
    line: SubscriptionContractLine,
    begins: datetime,
) -> PriceChange | None:
    """The planned price of ``line`` that a period starting at ``begins`` will
    have, by the rule `apply_contract` applies; None: the price in the terms
    stays. It writes nothing."""
    tenant_id = contract.tenant_id
    row = db.scalar(
        _planned(
            tenant_id,
            PriceChange.contract_id == contract.id,
            PriceChange.line_key == line.contract_line_key,
        )
    )
    if row is None or not matches(line, row) or str(contract.status) in ENDED:
        return None
    if protected(db, tenant_id, line):
        return None
    told = told_day(db, row)
    if _rise(row) and told is None:
        return None  # never applied silently
    floor = floor_of(row, told, int(str(_setting(db, tenant_id, PRICE_NOTICE_DAYS))))
    if _held(db, contract, floor) or _open(db, contract, "waiting"):
        return None
    return row if begins >= company_midnight(db, tenant_id, floor) else None


def apply_contract(
    db: Session,
    tenant_id: UUID,
    contract_id: UUID,
    now: datetime,
    *,
    ending: bool = False,
) -> int:
    """Apply what is due for one service; answers how many lines. ``ending``:
    its terms are about to close, so what is not due yet never comes."""
    contract = db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    query = _planned(tenant_id, PriceChange.contract_id == contract_id)
    rows = db.scalars(query.order_by(PriceChange.id).with_for_update()).all()
    if contract is None or not rows:
        return 0
    version = db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    today = company_day(db, tenant_id, now)
    notice = int(str(_setting(db, tenant_id, PRICE_NOTICE_DAYS)))
    due: list[tuple[datetime, PriceChange]] = []
    for row in rows:
        line = (
            None
            if version is None
            else db.scalar(
                select(SubscriptionContractLine).where(
                    SubscriptionContractLine.tenant_id == tenant_id,
                    SubscriptionContractLine.contract_version_id == version.id,
                    SubscriptionContractLine.contract_line_key == row.line_key,
                )
            )
        )
        if line is None or not matches(line, row):
            withdraw(db, row, "its terms changed since")
            continue
        if keeps := protected(db, tenant_id, line):
            withdraw(db, row, keeps)
            continue
        rise = _rise(row)
        if rise and row.told_on is None and (heard_on := told_day(db, row)):
            row.told_on, row.told_how = heard_on, "message"
        floor = floor_of(row, row.told_on, notice)
        why = _held(db, contract, floor)
        if not ending and str(contract.status) in ENDED:
            why = "the service ended"
        if why:
            withdraw(db, row, why)
            continue
        # only planned or only open: wait, it may be taken back
        if not ending and _open(db, contract, "waiting"):
            continue
        if rise and row.told_on is None:
            continue  # never applied silently
        if rise and row.said_day is not None and floor > row.said_day:
            row.said_day = floor
            _say(db, row, "moved")
        begins = boundary(db, contract, version, row.line_key, floor)
        if begins is not None and begins <= now:
            due.append((begins, row))
    applied: list[PriceChange] = []
    if due and version is not None:
        first = min(begins for begins, _row in due)
        applied = [row for begins, row in due if begins == first]
        _write(db, version, applied, first, now)
        for row in applied:
            row.state, row.applied_on = APPLIED, today
    if ending:
        for row in rows:
            if row.state == PLANNED:
                withdraw(db, row, "the service ended", say=False)
    db.flush()
    return len(applied)


__all__ = [
    "Move",
    "Terms",
    "apply_contract",
    "asked_until",
    "bind_price_messages",
    "boundary",
    "contracts_waiting",
    "moves",
    "save",
    "withdraw",
    "withdraw_plan",
]
