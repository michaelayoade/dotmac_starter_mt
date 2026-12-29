"""Pay for the next period: a prepaid customer pays ahead for exactly one.

The press names the period and the amount. The money is what the account has
unused, or is added by the usual road for this period only, and is held until
the renewal. The price shown is agreed for that one period: the charge takes no
more, and less where the price is lower by then; the tax is the day's. Nothing
is booked before the renewal, and nobody ever owes anything for a press."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import STAFF, ListContext, Worked
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import ShownOnce, give, outside_page
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import (
    _asked,
    _in_force,
    _line,
    _row_key,
    _versions,
    line_state,
    live_period,
    something_waits,
)
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
)
from dotmac_subscriptions.money import (
    Owed,
    accounts_of,
    ask_for_next_period,
    charging_since,
    free_to_hold,
    hold_next_period,
    lock_account,
    needs_period,
    next_period_asked,
    period_owed,
    prepaid_period_differs,
    refusals,
)
from dotmac_subscriptions.next_hold import (
    NO_PAYMENT,
    ON_GIVEN_BACK,
    PRESSES,
    offer_of,
    release,
    why_not_kept,
)
from dotmac_subscriptions.renewal_reads import _line_price, coming_price, free_for
from dotmac_subscriptions.rows import elsewhere
from dotmac_subscriptions.service import _cadence_from
from dotmac_subscriptions.settings import BUY_AHEAD
from dotmac_subscriptions.statuses import ENDED

_NOT_OFFERED: Final = "Paying ahead isn't offered for this service."
_PAID: Final = "The next period is already paid."


class NotOffered(Exception):
    """Why this can't be done now, in words the person reads."""


@dataclass(frozen=True)
class Quote:
    line: SubscriptionContractLine
    #: The number the charge of the period will have.
    number: int
    paid_until: date
    #: The price as a charge says it, and with the day's tax.
    price: Money
    total: Money
    extras: bool


def _next_of(
    db: Session, contract: SubscriptionContract, now: datetime
) -> tuple[SubscriptionLineCharge, SubscriptionContractLine, Any, datetime, bool]:
    """(the line's last charge, its terms then, the version, the moment the next
    period starts, whether there are add-ons) of the one line that keeps the
    service on."""
    tenant_id = contract.tenant_id
    versions = _versions(db, tenant_id, contract.id)
    keys = db.scalars(
        select(SubscriptionLineCharge.contract_line_key)
        .where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
        )
        .distinct()
    ).all()
    main, extras = [], False
    for line_key in keys:
        last = _asked(db, tenant_id, line_key)[-1]
        line = _line(db, tenant_id, last.contract_version_id, line_key)
        if line is not None and line.add_on:
            extras = True
        else:
            main.append(last)
    if len(main) != 1:
        raise NotOffered(_NOT_OFFERED)
    last = main[0]
    state = line_state(db, tenant_id, last)
    if state is None or state.state == "withdrawn" or state.ends_at is None:
        raise NotOffered("The current period isn't paid yet.")
    begins = state.ends_at + timedelta(days=last.moved_days)
    held = [v for v in versions if _line(db, tenant_id, v.id, last.contract_line_key)]
    version = _in_force(held, begins)
    if version is None:
        raise NotOffered("The service ends with the current period.")
    line = _line(db, tenant_id, version.id, last.contract_line_key)
    assert line is not None
    return last, line, version, begins, extras


def quote(db: Session, contract: SubscriptionContract, now: datetime) -> Quote:
    """The next period and what it costs, as the renewal would take it now."""
    tenant_id = contract.tenant_id
    account = contract.billing_account_id
    if elsewhere(contract):
        raise NotOffered("Charged elsewhere.")
    if not resolve(db, BUY_AHEAD, tenant_id=tenant_id):
        raise NotOffered(_NOT_OFFERED)
    if str(contract.status) != "active" or account is None:
        raise NotOffered("This service isn't running.")
    try:
        if needs_period(db, tenant_id, account, now):
            raise NotOffered(_NOT_OFFERED)
    except refusals():
        raise NotOffered(_NOT_OFFERED) from None
    if charging_since(db, tenant_id, now) is None or contract.held_for_payment:
        raise NotOffered(_NOT_OFFERED)
    if contract.customer_id is not None and account not in dict(
        accounts_of(db, tenant_id, contract.customer_id)
    ):
        raise NotOffered(_NOT_OFFERED)  # another customer's money is not set aside
    if something_waits(db, tenant_id, contract.id):
        raise NotOffered("The current renewal is waiting for money.")
    last, line, version, begins, extras = _next_of(db, contract, now)
    day = company_day(db, tenant_id, begins)
    if contract.planned_step == "end" and contract.planned_on < day:
        raise NotOffered("The service ends before the next period.")
    cadence = _cadence_from(version)
    if not never_stopped_for_money(db, tenant_id, contract.id) and (
        prepaid_period_differs(
            db,
            tenant_id,
            account,
            cadence.invoice_interval_unit.value,
            cadence.invoice_interval_count,
            now,
        )
    ):
        raise NotOffered(_NOT_OFFERED)
    found = coming_price(db, tenant_id, contract, last, kept=False)
    total = _line_price(db, tenant_id, contract, last, kept=False)
    if found is None or total is None or not total.amount:
        raise NotOffered(_NOT_OFFERED)
    return Quote(
        line,
        last.number + 1,
        day,
        found[0],
        total,
        extras,
    )


def _on_account(db: Session, contract: SubscriptionContract, said: Quote) -> Decimal:
    """The unused money this period may take now: what is left after what falls
    due before it, never more than its amount. Nothing where that isn't known."""
    account = contract.billing_account_id
    assert account is not None
    left = free_for(db, contract.tenant_id, contract, said.paid_until)[2]
    if left is None:
        return Decimal(0)
    free = free_to_hold(db, TenantScope(contract.tenant_id), account)
    return max(min(left.amount, free, said.total.amount), Decimal(0))


def buy_works(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> Worked:
    """What is read before the press: the period and the amount."""
    contract = ctx.db.get(SubscriptionContract, UUID(str(record_id)))
    if contract is None or contract.tenant_id != ctx.tenant_id:
        return Worked()
    try:
        said = quote(ctx.db, contract, ctx.now)
    except NotOffered:
        return Worked()  # the command says why
    code = said.total.currency.code
    there = _on_account(ctx.db, contract, said)
    columns = [
        "Pays for the period after",
        "Amount, with tax as on the day",
        "Unused money already there",
        "Left to pay",
    ]
    row = [
        f"{said.paid_until:%d %B %Y}",
        f"{code} {said.total.amount:,f}",
        f"{code} {there:,f}",
        f"{code} {said.total.amount - there:,f}",
    ]
    if said.extras:
        columns.append("Not in it")
        row.append("Additions charged by themselves")
    return Worked(columns=tuple(columns), rows=(tuple(row),))


def _blocked(words: str) -> ConflictError:
    return ConflictError(words, code="blocked")


def buy(ctx: ListContext, contract_id: UUID, *, right: str, code: str) -> None:
    """In the action's command, the service locked. Money already there is held
    at once; otherwise a customer is sent to add exactly what is left to pay."""
    db, tenant_id = ctx.db, ctx.tenant_id
    contract = db.get(SubscriptionContract, contract_id)
    assert contract is not None
    try:
        said = quote(db, contract, ctx.now)
    except NotOffered as refusal:
        raise _blocked(str(refusal)) from None
    account = contract.billing_account_id
    assert account is not None
    lock_account(db, tenant_id, account)
    confirm_worked()  # another period or amount than was read: shown again
    line_key = said.line.contract_line_key
    row = live_period(db, tenant_id, line_key, lock=True)
    if row is not None and row.state == "held" and row.number == said.number:
        raise _blocked(_PAID)
    offer_id = offer_of(db, said.line)
    assert offer_id is not None
    if row is not None and (
        (row.number, row.total, row.price, row.billing_account_id)
        != (said.number, said.total.amount, said.price.amount, account)
    ):
        release(ctx, row, "given_back", "replaced by a new press", right=right)
        row = None
    if row is None:
        row = SubscriptionNextPeriod(
            tenant_id=tenant_id,
            contract_id=contract.id,
            line_key=line_key,
            billing_account_id=account,
            number=said.number,
            offer_id=offer_id,
            quantity=said.line.quantity,
            unit_price=said.line.unit_price,
            price=said.price.amount,
            total=said.total.amount,
            currency=said.total.currency.code,
            state="waiting",
            asked_at=ctx.now,
        )
        db.add(row)
        db.flush()
    scope = TenantScope(tenant_id)
    to_pay = said.total.amount - _on_account(db, contract, said)
    if not to_pay:
        row.hold_id = hold_next_period(
            db,
            scope,
            _owed(row),
            key=f"next-period:{row.id}:hold",
            at=ctx.now,
            right=right,
        )
        row.state, row.held_at = "held", ctx.now
        db.flush()
        return
    if ctx.audience == STAFF:
        raise _blocked("The account doesn't have that much unused money.")
    person: Any = signed_in_person(db)
    address = str(getattr(person, "email", "") or "").strip().lower()
    if not address:
        raise _blocked("Add money to your account first, then press again.")
    try:
        asked = Money.of(to_pay, said.total.currency)
        done = ask_for_next_period(db, tenant_id, account, row.id, asked, address)
    except LinkRefused as refusal:
        raise _blocked(str(refusal.words)) from None
    if done.go_to:
        give(
            code,
            lambda: outside_page(db, tenant_id, done.go_to, done.delivery_id),
        )
    elif done.again:
        give(code, lambda: ShownOnce("Payment", "Being prepared: press again."))


def take_back(ctx: ListContext, contract_id: UUID, *, right: str) -> None:
    """The money is unused again and the agreed price is gone."""
    rows = _live_of(ctx.db, ctx.tenant_id, contract_id)
    if not rows:
        raise _blocked("Nothing is paid ahead.")
    for row in rows:
        release(ctx, row, "given_back", "taken back", right=right)


def _live_of(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> list[SubscriptionNextPeriod]:
    return list(
        db.scalars(
            select(SubscriptionNextPeriod).where(
                SubscriptionNextPeriod.tenant_id == tenant_id,
                SubscriptionNextPeriod.contract_id == contract_id,
                SubscriptionNextPeriod.state.in_(("waiting", "held")),
            )
        ).all()
    )


def live_ids(db: Session, tenant_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(SubscriptionNextPeriod.id)
            .where(
                SubscriptionNextPeriod.tenant_id == tenant_id,
                SubscriptionNextPeriod.state.in_(("waiting", "held")),
            )
            .order_by(SubscriptionNextPeriod.id)
        ).all()
    )


def why_stale(db: Session, row: SubscriptionNextPeriod, now: datetime) -> str | None:
    """Why this record can no longer be used; None: it stands."""
    tenant_id = row.tenant_id
    contract = db.get(SubscriptionContract, row.contract_id)
    if contract is None:
        return "the service ended"
    history = _asked(db, tenant_id, row.line_key)
    if (
        history
        and row.state == "held"
        and history[-1].number == row.number
        and str(contract.status) not in ENDED
        and contract.billing_account_id == row.billing_account_id
    ):
        # charged, and waiting for the rest: the money stays for it (D-755)
        state = line_state(db, tenant_id, history[-1])
        if state is not None and state.state in ("waiting", "needs_a_look"):
            return None
    if not history or history[-1].number + 1 != row.number:
        return "that period was already charged"
    last = history[-1]
    state = line_state(db, tenant_id, last)
    begins = (
        now
        if state is None or state.ends_at is None
        else state.ends_at + timedelta(days=last.moved_days)
    )
    versions = [
        v
        for v in _versions(db, tenant_id, contract.id)
        if _line(db, tenant_id, v.id, row.line_key)
    ]
    version = _in_force(versions, max(begins, now))
    line = version and _line(db, tenant_id, version.id, row.line_key)
    if why := why_not_kept(db, contract, row, line):
        return why
    account = contract.billing_account_id
    assert account is not None
    try:
        if needs_period(db, tenant_id, account, now):
            return "the account is now billed after use"
    except refusals():
        return "the account's terms are missing"
    if contract.planned_step == "end" and contract.planned_on < company_day(
        db, tenant_id, begins
    ):
        return "the service ends before that period"
    if row.state == "waiting" and not next_period_asked(db, tenant_id, row.id):
        return NO_PAYMENT
    return None


def give_back_if_stale(
    ctx: ListContext, period_id: UUID, *, right: str | None = None
) -> bool:
    row = ctx.db.get(SubscriptionNextPeriod, period_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return False
    why = why_stale(ctx.db, row, ctx.now)
    if why is None:
        return False
    more = {} if right is None else {"right": right}
    return release(ctx, row, "given_back", why, **more)


def check_service(
    ctx: ListContext, contract_id: UUID, *, right: str | None = None
) -> None:
    """Give back at once what a step just taken has made impossible."""
    for row in _live_of(ctx.db, ctx.tenant_id, contract_id):
        give_back_if_stale(ctx, row.id, right=right)


def _owed(row: SubscriptionNextPeriod) -> Owed:
    charge = SubscriptionLineCharge(
        contract_line_key=row.line_key, number=row.number, again=0
    )
    return period_owed(
        billing_account_id=row.billing_account_id,
        total=Money.of(Decimal(row.total), currency(row.currency)),
        waiting=row.state == "waiting",
        key=_row_key(charge),
    )


class _Owner:
    """Money flows' `PeriodOwner`."""

    def _row(
        self, db: Session, tenant_id: UUID, period_id: UUID
    ) -> SubscriptionNextPeriod | None:
        return db.scalars(
            select(SubscriptionNextPeriod)
            .where(
                SubscriptionNextPeriod.tenant_id == tenant_id,
                SubscriptionNextPeriod.id == period_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()

    def account(self, db: Session, tenant_id: UUID, period_id: UUID) -> UUID | None:
        row = db.get(SubscriptionNextPeriod, period_id)
        if row is None or row.tenant_id != tenant_id:
            return None
        return row.billing_account_id

    def owed(self, db: Session, tenant_id: UUID, period_id: UUID) -> Owed | None:
        row = self._row(db, tenant_id, period_id)
        if row is None:
            return None
        owed = _owed(row)
        # a record that no longer stands takes no money: the run ends it
        stands = why_stale(db, row, datetime.now(UTC)) in (None, NO_PAYMENT)
        return owed if stands else None

    def held(
        self, db: Session, tenant_id: UUID, period_id: UUID, hold_id: UUID
    ) -> None:
        row = self._row(db, tenant_id, period_id)
        assert row is not None
        row.state, row.hold_id = "held", hold_id
        row.held_at = datetime.now(UTC)
        db.flush()

    def not_held(self, db: Session, tenant_id: UUID, period_id: UUID) -> None:
        row = self._row(db, tenant_id, period_id)
        if row is None or row.state != "waiting":
            return
        now = datetime.now(UTC)
        why = why_stale(db, row, now)
        if why in (None, NO_PAYMENT):
            why = "the payment did not cover the price"
        row.state, row.why, row.ended_at = "given_back", why[:120], now
        db.flush()
        for told in ON_GIVEN_BACK:
            told(db, row, why, now)

    def used(self, db: Session, tenant_id: UUID, hold_id: UUID) -> None:
        row = db.scalars(
            select(SubscriptionNextPeriod)
            .where(
                SubscriptionNextPeriod.tenant_id == tenant_id,
                SubscriptionNextPeriod.hold_id == hold_id,
                SubscriptionNextPeriod.state == "held",
            )
            .with_for_update()
        ).one_or_none()
        if row is None:
            return
        row.state, row.why, row.ended_at = "used", None, datetime.now(UTC)
        db.flush()

    def still_held(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, UUID]]:
        return [
            (row.billing_account_id, row.hold_id)
            for row in db.scalars(
                select(SubscriptionNextPeriod).where(
                    SubscriptionNextPeriod.tenant_id == tenant_id,
                    SubscriptionNextPeriod.state == "held",
                    SubscriptionNextPeriod.hold_id.is_not(None),
                )
            )
        ]

    def let_go(self, db: Session, tenant_id: UUID, hold_id: UUID) -> None:
        row = db.scalars(
            select(SubscriptionNextPeriod)
            .where(
                SubscriptionNextPeriod.tenant_id == tenant_id,
                SubscriptionNextPeriod.hold_id == hold_id,
                SubscriptionNextPeriod.state == "held",
            )
            .with_for_update()
        ).one_or_none()
        if row is None:
            return
        row.state, row.why = "given_back", "the money did not stay"
        row.ended_at = datetime.now(UTC)
        db.flush()
        for told in ON_GIVEN_BACK:
            told(db, row, row.why, row.ended_at)


OWNER: Final = _Owner()
PRESSES[:] = [
    SimpleNamespace(
        buy=buy, buy_works=buy_works, take_back=take_back, check_service=check_service
    )
]
