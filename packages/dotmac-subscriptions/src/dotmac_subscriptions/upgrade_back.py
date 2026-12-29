"""An upgrade counts when it is paid. When the bank takes the difference back
from a customer who pays ahead, they are told at once; unpaid on the named day,
the old terms are written again from that day and nothing is owed for the days
between. The named day is never later than the end of the paid period, so the
next one is asked at the old price; after that end nothing is asked for the
difference. Who has paid the dearer price for a later period keeps the change:
it counts, and the unpaid difference is dropped. Who pays after use owes an
ordinary invoice: nothing changes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions import charges, plan_change
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionLineCharge,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import (
    charge_state,
    lock_account,
    needs_period,
    refusals,
)
from dotmac_subscriptions.service import _stored_utc, line_input
from dotmac_subscriptions.settings import PREPAID_WARN_DAYS
from dotmac_subscriptions.statuses import ENDED

#: ``tell(db, tenant_id, contract, change, bounced, now)``: says once that the
#: change goes back on ``change.back_on``; answers when the message was handed
#: over, None while it was not. Bound where the notices are composed.
_WARNING: list[Callable[..., datetime | None]] = []
#: How long after its period a bounce of the difference is still looked for.
_BOUNCE_REACHES: Final = timedelta(days=400)


def bind_upgrade_warning(tell: Callable[..., datetime | None]) -> None:
    _WARNING[:] = [tell]


def bounced_unpaid(
    db: Session, tenant_id: UUID, change: SubscriptionPlanChange
) -> datetime | None:
    """When money of the difference went back that has not come in again."""
    if change.closed:
        return None  # dropped: the change counts without it
    base = charges.change_charge(db, change)
    if base is None:
        return None
    amounts = list(change.asked_again or [])
    if charges._unclear(db, tenant_id, base, amounts):
        return None  # listed for a person
    if not any(
        charges._went_back(db, tenant_id, base, n) for n in range(len(amounts) + 1)
    ):
        return None
    if amounts:
        if amounts[-1].startswith("v"):
            return None  # voided by a person, not bounced
        newest = charge_state(db, tenant_id, charges._version_key(base, len(amounts)))
        if newest is not None and newest.state in ("paid", "invoiced"):
            return None
    times = (
        getattr(
            charge_state(db, tenant_id, charges._version_key(base, n)),
            "bounced_at",
            None,
        )
        for n in range(len(amounts) + 1)
    )
    return max((_stored_utc(t) for t in times if t is not None), default=None)


def upgrades_applied(
    db: Session, tenant_id: UUID, now: datetime, account_id: UUID | None = None
) -> list[UUID]:
    """Upgrades whose difference may still bounce or be unpaid."""
    query = (
        select(SubscriptionPlanChange.id)
        .join(
            SubscriptionContract,
            SubscriptionContract.id == SubscriptionPlanChange.contract_id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionPlanChange.tenant_id == tenant_id,
            SubscriptionPlanChange.state == "applied",
            SubscriptionPlanChange.new_price > SubscriptionPlanChange.old_price,
            SubscriptionPlanChange.closed.is_(False),
            SubscriptionPlanChange.period_ends_at > now - _BOUNCE_REACHES,
        )
        .order_by(SubscriptionPlanChange.changed_at)
    )
    if account_id is not None:
        query = query.where(SubscriptionContract.billing_account_id == account_id)
    return list(db.scalars(query))


def paid_later(db: Session, tenant_id: UUID, change: SubscriptionPlanChange) -> bool:
    """Whether a later period of the line is paid at the dearer price, and that
    money is still in."""
    if change.paid_number is None:
        return False
    for row in db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.tenant_id == tenant_id,
            SubscriptionLineCharge.contract_line_key == change.contract_line_key,
            SubscriptionLineCharge.number > change.paid_number,
        )
    ):
        if row.free:
            continue
        line = charges._line(
            db, tenant_id, row.contract_version_id, change.contract_line_key
        )
        if line is None or line.offer_version_id != change.offer_version_id:
            continue
        state = charges.line_state(db, tenant_id, row)
        if (
            state is not None
            and state.state in ("paid", "invoiced")
            and not getattr(state, "money_went_back", False)
        ):
            return True
    return False


def changed_since(
    db: Session, tenant_id: UUID, change: SubscriptionPlanChange, now: datetime
) -> bool:
    """Whether a later change of the line has been applied: going up, down and
    up again names the same plan, and the later one is not this one."""
    return (
        db.scalar(
            select(SubscriptionPlanChange.id)
            .where(
                SubscriptionPlanChange.tenant_id == tenant_id,
                SubscriptionPlanChange.contract_id == change.contract_id,
                SubscriptionPlanChange.contract_line_key == change.contract_line_key,
                SubscriptionPlanChange.state == "applied",
                SubscriptionPlanChange.changed_at > change.changed_at,
                # one agreed for a later day has not come
                SubscriptionPlanChange.starts_at <= now,
            )
            .limit(1)
        )
        is not None
    )


def lock_contracts(db: Session, tenant_id: UUID, change_id: UUID) -> None:
    """All contracts of the change's account, in one order, before any money."""
    account = db.scalar(
        select(SubscriptionContract.billing_account_id)
        .join(
            SubscriptionPlanChange,
            SubscriptionPlanChange.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionPlanChange.id == change_id,
        )
    )
    if account is not None:
        db.scalars(
            select(SubscriptionContract.id)
            .where(
                SubscriptionContract.tenant_id == tenant_id,
                SubscriptionContract.billing_account_id == account,
            )
            .order_by(SubscriptionContract.id)
            .with_for_update()
        ).all()


def take_back_unpaid(ctx: ListContext, change_id: UUID) -> bool:
    """Warn, or on the day write the old terms again. True: taken back."""
    db, tenant_id, now = ctx.db, ctx.tenant_id, ctx.now
    # the contracts first, then the change: the order every other road locks in
    lock_contracts(db, tenant_id, change_id)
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
    if (
        contract is None
        or change is None
        or change.state != "applied"
        or str(contract.status) in ENDED
        or contract.billing_account_id is None
    ):
        return False
    try:
        if needs_period(db, tenant_id, contract.billing_account_id, now):
            return False
    except refusals():
        return False
    lock_account(db, tenant_id, contract.billing_account_id)  # paid or not, once
    bounced = bounced_unpaid(db, tenant_id, change)
    if bounced is None:
        # paid again, or never went: a later bounce is told anew, on its own day
        if change.back_on is not None or change.back_told_at is not None:
            change.back_on = change.back_told_at = None
            db.flush()
        return False
    if paid_later(db, tenant_id, change):
        change.closed = True  # it counts; the difference is not asked any more
        change.back_on = change.back_told_at = None
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            actor_id=ctx.actor_id,
            action=plan_change.PLAN_CHANGED_EVENT,
            entity_type="subscription",
            entity_id=str(contract.id),
            details={"difference_dropped": True, "why": "a later period is paid"},
        )
        db.flush()
        return False
    current = plan_change._effective(db, tenant_id, contract.id)
    if current is None:
        return False
    # the terms that run today: later ones may be written already
    ahead = _stored_utc(current.starts_at) > now
    running = (
        charges._in_force(charges._versions(db, tenant_id, contract.id), now)
        if ahead
        else current
    )
    if running is None:
        return False
    lines = plan_change._lines(db, tenant_id, running.id)
    held = next(
        (x for x in lines if x.contract_line_key == change.contract_line_key), None
    )
    # changed again meanwhile: that one is in force, not this
    today = company_day(db, tenant_id, now)
    last_day = company_day(db, tenant_id, _stored_utc(change.period_ends_at))
    over = _stored_utc(change.period_ends_at) <= now
    if (
        held is None
        or held.offer_version_id != change.offer_version_id
        or changed_since(db, tenant_id, change, now)
    ):
        if over:  # nothing is asked for it after its period
            change.closed = True
            db.flush()
        return False
    before = charges._in_force(
        charges._versions(db, tenant_id, contract.id),
        _stored_utc(change.changed_at),
    )
    old = (
        None
        if before is None
        else charges._line(db, tenant_id, before.id, change.contract_line_key)
    )
    if old is None:
        return False
    days = max(int(str(charges._setting(db, tenant_id, PREPAID_WARN_DAYS) or 0)), 1)
    if change.back_on is None:
        # never later than the paid period: the next one is asked at the old price
        change.back_on = max(min(today + timedelta(days=days), last_day), today)
    ending = last_day <= today  # no day left to warn in
    since: datetime | None = bounced  # no messages composed: from the bounce
    if _WARNING:
        since = _WARNING[0](db, tenant_id, contract, change, bounced, now)
        if since is None and not ending:
            if change.back_on <= today:
                # its day passed unsent: given anew, never left empty, so
                # that who can't be reached stays on the list
                change.back_on = min(today + timedelta(days=days), last_day)
            db.flush()
            return False
        change.back_told_at = since
    if not ending and (
        today < change.back_on
        or not charges.full_days_since(_stored_utc(since or bounced), days, now)
    ):
        db.flush()
        return False
    # what of the difference is still in: its days from today go to the account
    spans = change.asked_spans or []
    asked = [Decimal(span[0]) for span in spans]
    difference = change.new_price - change.old_price
    fulls = [difference, *asked]
    rates = charges._live_rates(db, tenant_id, change, difference)
    for n, rate in enumerate(rates):
        # nothing is left of a period that is over and was not moved by a pause
        if rate > 0 and not (over and not change.days_moved):
            charges.give_back(
                ctx,
                charges._Part(
                    charges._key(change.id, 0, n),
                    rate,
                    rate,
                    change.days_moved,
                    full=fulls[n],
                ),
                rate,
                now,
                "change of plan not paid",
                moved=change.days_moved,
                ref=f"back:{change.id}",
            )

    def write_before(terms: Any, those: Any) -> None:
        """``terms`` again, the line as it was before the upgrade."""
        plan_change._write_again(
            db,
            terms,
            terms,
            max(now, _stored_utc(terms.starts_at) + timedelta(seconds=1)),
            request=f"back:{change.id}",
            now=now,
            lines=tuple(
                line_input(old, quantity=x.quantity)
                if x.contract_line_key == change.contract_line_key
                else line_input(x)
                for x in those
            ),
            actor=ctx.actor_id,
            reason="the difference of the change was not paid",
        )

    # where later terms stand nothing can be written before them
    if not ahead:
        write_before(current, lines)
    if contract.description == held.description:
        contract.description = old.description
    change.state = "lapsed"  # nothing is asked for it any more
    change.booked = True
    change.closed = True  # money that comes now stays on the account
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        actor_id=ctx.actor_id,
        action=plan_change.PLAN_CHANGED_EVENT,
        entity_type="subscription",
        entity_id=str(contract.id),
        details={"taken_back": True, "why": "the difference was not paid"},
    )
    db.flush()
    if ahead:
        # later terms that still carry the dear line, as a paid extra from a
        # later day copies it, are written again: a price change of the dear
        # plan would otherwise reach this customer (D-934)
        later = plan_change._lines(db, tenant_id, current.id)
        dear = next(
            (x for x in later if x.contract_line_key == change.contract_line_key),
            None,
        )
        if dear is not None and charges.held_instead(db, tenant_id, dear) is not dear:
            write_before(current, later)
            db.flush()
    return True


__all__ = [
    "bind_upgrade_warning",
    "bounced_unpaid",
    "take_back_unpaid",
    "upgrades_applied",
]
