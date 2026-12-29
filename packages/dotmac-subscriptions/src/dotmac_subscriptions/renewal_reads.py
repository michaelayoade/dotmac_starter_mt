"""What a prepaid service takes from the balance next: the day, what the period
costs and what is still missing. One reading for the portal's line and for the
messages, so they never say different things. It reads only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.money import Money
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import (
    TERMS_AHEAD,
    _asked,
    _charge,
    _discounted,
    _in_force,
    _line,
    _row_key,
    _versions,
    charge_account,
    company_midnight,
    contract_of,
    line_state,
    live_period,
    read_charge,
)
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.money import (
    charging_from,
    documents_refusals,
    tax_on,
    unused_money,
    waiting_in_order,
    waits_behind_services,
)
from dotmac_subscriptions.next_hold import why_not_kept
from dotmac_subscriptions.price_changes import takes

#: A charge already waiting for money falls due before any day.
NOW: Final = date.min


def next_taken(
    db: Session, tenant_id: UUID, contract: SubscriptionContract
) -> tuple[date, list[SubscriptionLineCharge]] | None:
    """What a service takes next: its day (``NOW`` while a charge waits) and the
    last charge of each line in it. The day and "waiting" are those of the lines
    that keep the service on; an add-on counts only where it falls due on that
    same day. An add-on alone says nothing about the service."""
    versions = _versions(db, tenant_id, contract.id)
    keys = db.scalars(
        select(SubscriptionLineCharge.contract_line_key)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
        )
        .distinct()
    ).all()
    #: (keeps the service on, day, last charge); ``NOW`` while it waits
    found: list[tuple[bool, date, SubscriptionLineCharge]] = []
    for line_key in keys:
        last = _asked(db, tenant_id, line_key)[-1]
        state = line_state(db, tenant_id, last)
        if state is None:
            continue
        line = _line(db, tenant_id, last.contract_version_id, line_key)
        keeps = line is None or not line.add_on
        if state.state == "waiting":
            found.append((keeps, NOW, last))
            continue
        if state.ends_at is None:
            continue
        ends = state.ends_at + timedelta(days=last.moved_days)
        held = [v for v in versions if _line(db, tenant_id, v.id, line_key)]
        if _in_force(held, ends) is None:
            continue  # the line ends with this period
        found.append((keeps, company_day(db, tenant_id, ends), last))
    own = [day for keeps, day, _ in found if keeps]
    if not own:
        return None
    day = min(own)
    return day, [row for _, when, row in found if when == day]


def price_of(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    rows: list[SubscriptionLineCharge],
) -> Money | None:
    """What the coming periods of these lines will cost, VAT included: THE one
    reading of it, for the portal's line, the messages and buying ahead. It
    takes the price of the terms for that day, a new price already announced,
    the discount that still runs and that day's VAT. None where it can't be
    said."""
    total: Money | None = None
    for last in rows:
        price = _line_price(db, tenant_id, contract, last)
        if price is None:
            return None
        total = price if total is None else total + price
    return total


#: what writing a charge out reads of a line of the terms
_TERMS = (
    "tax_category",
    "price_includes_tax",
    "unit_price",
    "currency",
    "scale",
    "quantity",
    "discount_amount",
    "offer_version_id",
    "offer_version",
    "description",
    "add_on",
    "contract_line_key",
)


def coming_price(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    last: SubscriptionLineCharge,
    *,
    kept: bool = True,
) -> tuple[Money, bool, str, datetime] | None:
    """(price before VAT, whether it includes it, VAT category, the moment the
    period starts) of the period after ``last``, which is waiting or paid.
    ``kept``: a price agreed by paying ahead caps it."""
    history = _asked(db, tenant_id, last.contract_line_key)
    state = line_state(db, tenant_id, last)
    if state is None:
        return None
    if state.state == "waiting":
        # asked already: the charge as it is read now, its discount and all
        charge = read_charge(db, tenant_id, _row_key(last))
        if charge is None:
            return None
        return (
            charge.price,
            charge.price_includes_tax,
            charge.tax_category,
            datetime.now(UTC),
        )
    if state.ends_at is None:
        return None
    moment = state.ends_at + timedelta(days=last.moved_days)
    held = [
        v
        for v in _versions(db, tenant_id, contract.id)
        if _line(db, tenant_id, v.id, last.contract_line_key)
    ]
    version = _in_force(held, moment)
    if version is None:
        return None
    line = _line(db, tenant_id, version.id, last.contract_line_key)
    if line is None:
        return None
    day = company_day(db, tenant_id, moment)
    terms = terms_ahead(db, contract, line, moment)
    # written out by the one way a charge is, and never kept
    asked = SubscriptionLineCharge(
        contract_line_key=last.contract_line_key,
        number=last.number + 1,
        again=0,
        period_index=None,
        starts_at=None,
        ends_at=None,
        due_at=moment,
        discounted=_discounted(db, tenant_id, line, history, day),
    )
    bought = live_period(db, tenant_id, last.contract_line_key) if kept else None
    if (
        bought is not None
        and bought.number == asked.number
        and why_not_kept(db, contract, bought, line) is None
    ):
        asked.agreed_price = bought.price
    charge = _charge(contract, version, terms, asked)
    if charge is None:
        return None
    return charge.price, charge.price_includes_tax, charge.tax_category, moment


def _line_price(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    last: SubscriptionLineCharge,
    *,
    kept: bool = True,
) -> Money | None:
    """``last`` is the line's newest charge: waiting, or paid."""
    account = contract.billing_account_id
    if account is None:
        return None
    found = coming_price(db, tenant_id, contract, last, kept=kept)
    if found is None:
        return None
    price, includes, category, moment = found
    if not price.amount:
        return price
    try:
        return tax_on(
            db,
            tenant_id=tenant_id,
            category=category,
            amount=price,
            price_includes_tax=includes,
            day=company_day(db, tenant_id, moment),
            billing_account_id=account,
        )[2]
    except documents_refusals():
        return None


def held_for(
    db: Session, tenant_id: UUID, rows: list[SubscriptionLineCharge]
) -> Decimal:
    """What is already held for the coming periods after ``rows``."""
    total = Decimal(0)
    for last in rows:
        bought = live_period(db, tenant_id, last.contract_line_key)
        if (
            bought is not None
            and bought.state == "held"
            and bought.number == last.number + 1
        ):
            total += bought.total
    return total


def terms_ahead(
    db: Session,
    contract: SubscriptionContract,
    line: SubscriptionContractLine,
    begins: datetime,
) -> Any:
    """``line`` with the price a period starting at ``begins`` will have."""
    planned = takes(db, contract, line, begins)
    if planned is None:
        return line
    terms = SimpleNamespace(**{name: getattr(line, name) for name in _TERMS})
    terms.unit_price = planned.new_price
    terms.discount_amount = planned.new_discount
    return terms


TERMS_AHEAD[:] = [terms_ahead]


@dataclass(frozen=True)
class Item:
    """One thing that takes money of an account."""

    contract_id: UUID | None
    #: The day it falls due; ``NOW``: it waits already.
    day: date
    #: With tax.
    total: Decimal
    #: It keeps a service on, so money pays it before what does not.
    first: bool
    #: Where it keeps nothing on: it is paid only when no service charge that
    #: falls due by its day is unpaid (used days paid first, as set, do not).
    behind: bool = True

    @property
    def waiting(self) -> bool:
        return self.day == NOW


@dataclass(frozen=True)
class Ahead:
    """The charge run played ahead for one account, up to a day."""

    have: Money
    #: In the order money takes them: what waits, then by the day it falls due.
    items: tuple[Item, ...]
    #: Services with something whose amount can't be said.
    unknown: frozenset[UUID | None]

    def covered(self, money: Decimal) -> tuple[list[Item], Decimal]:
        """What ``money`` pays, whole charges only, and what is left of it."""
        paid: list[Item] = []
        left = money
        rest = list(self.items)
        owing = [one for one in rest if one.first]
        taken = True
        while taken:  # what waited behind a service is taken once it is paid
            taken = False
            for one in list(rest):
                if (
                    not one.first
                    and one.behind
                    and any(other.day <= one.day for other in owing)
                ):
                    continue
                if one.total <= left:
                    left -= one.total
                    paid.append(one)
                    rest = [other for other in rest if other is not one]
                    owing = [other for other in owing if other is not one]
                    taken = True
        return paid, left

    def to_add(self, of: Callable[[Item], bool]) -> Money | None:
        """What must be added so that everything ``of`` chooses is paid, in the
        order money is really taken; None where an amount can't be said."""
        wanted = [one for one in self.items if of(one)]
        if self.unknown and any(
            of(Item(one, NOW, Decimal(0), True)) for one in self.unknown
        ):
            return None
        total = sum((one.total for one in wanted), Decimal(0))
        more = max(total - self.have.amount, Decimal(0))
        for _ in range(len(self.items) + 1):
            paid, left = self.covered(self.have.amount + more)
            missed = [one for one in wanted if not any(one is p for p in paid)]
            if not missed:
                break
            # something that isn't wanted took a part of it first
            short = sum((one.total for one in missed), Decimal(0)) - left
            more += max(short, Decimal("0.01"))
        return Money.of(more, self.have.currency)


def _held_of(db: Session, tenant_id: UUID, charge: Any) -> Decimal:
    """What is held, paid ahead, for this coming charge."""
    if not charge.contract_line_ref:
        return Decimal(0)
    bought = live_period(db, tenant_id, UUID(charge.contract_line_ref))
    if (
        bought is None
        or bought.state != "held"
        or charge.key.source_fact_version.split(".")[0] != str(bought.number)
    ):
        return Decimal(0)
    return Decimal(bought.total)


def ahead(
    db: Session, tenant_id: UUID, account_id: UUID, through: date, now: datetime
) -> Ahead:
    """THE one reading of everything that takes money of an account up to and
    including ``through``: what waits, as money flows would pay it, and what the
    charge run would ask, by the run itself, writing nothing."""
    unknown: set[UUID | None] = set()
    items: list[Item] = []
    for key, due, first, behind in waiting_in_order(db, tenant_id, account_id, now):
        contract_id = contract_of(db, tenant_id, key)
        if due is None:
            unknown.add(contract_id)
        else:
            items.append(Item(contract_id, NOW, due.amount, first, behind))
    from_day = charging_from(db, tenant_id)
    coming: list[Item] = []
    if from_day is not None:
        as_of = company_midnight(db, tenant_id, through + timedelta(days=1))
        reader: Any = SimpleNamespace(db=db, tenant_id=tenant_id)
        report = charge_account(
            reader,
            account_id,
            as_of - timedelta(seconds=1),
            from_day,
            saving=False,
            held_back=True,
        )
        held = {str(line_key) for line_key in report.held}
        for contract_id, charge in report.charges:
            day = company_day(db, tenant_id, charge.due_at)
            if day > through:
                continue
            try:
                total = tax_on(
                    db,
                    tenant_id=tenant_id,
                    category=charge.tax_category,
                    amount=charge.price,
                    price_includes_tax=charge.price_includes_tax,
                    day=day,
                    billing_account_id=account_id,
                )[2]
            except documents_refusals():
                unknown.add(contract_id)
                continue
            first = charge.service_ref is not None
            behind = waits_behind_services(
                db, tenant_id, charge.key, charge.service_ref
            )
            # a bounced period waits now, whatever day it starts on
            when = NOW if charge.key.source_fact_id in held else day
            left = total.amount - _held_of(db, tenant_id, charge)
            if left <= 0:
                continue  # paid ahead: it takes no unused money
            coming.append(Item(contract_id, when, left, first, behind))
        for line_key in report.unpriced:
            unknown.add(
                db.scalars(
                    select(SubscriptionLineCharge.contract_id)
                    .where(
                        SubscriptionLineCharge.tenant_id == tenant_id,
                        SubscriptionLineCharge.contract_line_key == line_key,
                    )
                    .limit(1)
                ).first()
            )
    # on one day: used days paid before all, then what keeps a service on
    coming.sort(
        key=lambda one: (
            one.day,
            1 if one.first else 2 if one.behind else 0,
            str(one.contract_id),
        )
    )
    return Ahead(
        unused_money(db, tenant_id, account_id),
        (*items, *coming),
        frozenset(unknown),
    )


def free_for(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    day: date,
) -> tuple[Money, Decimal | None, Money | None]:
    """The money free for this service's renewal of ``day``: (the account's
    unused money, what everything else takes of it first, what is left for this
    one). The last two are None where an earlier amount isn't known."""
    account = contract.billing_account_id
    assert account is not None
    through = company_day(db, tenant_id, datetime.now(UTC)) if day == NOW else day
    played = ahead(db, tenant_id, account, through, datetime.now(UTC))
    have = played.have
    if played.unknown - {contract.id}:
        return have, None, None
    others = tuple(one for one in played.items if one.contract_id != contract.id)
    # what would be paid of the others without this service: the rest waits
    paid, left = Ahead(have, others, frozenset()).covered(have.amount)
    before = have.amount - left
    return have, before, Money.of(left, have.currency)


def still_missing(
    db: Session,
    tenant_id: UUID,
    contract: SubscriptionContract,
    found: tuple[date, list[Any]],
) -> tuple[Money, Money, Decimal | None, Money | None] | None:
    """(what the renewal of ``found`` needs, the account's unused money, what
    else takes of it first, what is to be added for the whole account so that it
    is paid). The last two are None where an earlier amount isn't known; the
    whole answer where this one isn't."""
    day, rows = found
    needs = price_of(db, tenant_id, contract, rows)
    account = contract.billing_account_id
    if needs is None or account is None:
        return None
    if held := held_for(db, tenant_id, rows):
        # what is held for it is not money still needed
        needs = Money.of(max(needs.amount - held, Decimal(0)), needs.currency)
    now = datetime.now(UTC)
    through = company_day(db, tenant_id, now) if day == NOW else day
    played = ahead(db, tenant_id, account, through, now)
    short = played.to_add(lambda one: one.contract_id == contract.id)
    if short is None or played.unknown:
        return needs, played.have, None, None
    # what money takes before it gets to this service, for the words
    earlier: list[Item] = []
    for one in played.items:
        if one.contract_id == contract.id:
            break
        earlier.append(one)
    _, left = Ahead(played.have, tuple(earlier), frozenset()).covered(
        played.have.amount
    )
    return needs, played.have, played.have.amount - left, short
