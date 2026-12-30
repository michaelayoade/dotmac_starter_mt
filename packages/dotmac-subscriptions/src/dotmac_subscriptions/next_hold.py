"""The money held for a period paid ahead: whether it still stands, and taking
it for the charge or giving it back. What a customer presses is `next_period`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_durable_timers import enqueue_task
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import (
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
)
from dotmac_subscriptions.money import (
    Charge,
    ask_for_charges,
    lock_account,
    release_next_period,
)
from dotmac_subscriptions.statuses import ENDED, NotCharged, PriceSource

#: The right the module's own release of its hold is asked under: whoever may
#: end a service, and the charge run.
RELEASE_RIGHT: Final = "subscriptions.subscription.cancel"

#: Told when money paid ahead is given back, in the same save:
#: ``(db, row, reason, now)``. Bound where messages are composed.
ON_GIVEN_BACK: Final[list[Callable[[Session, Any, str, datetime], None]]] = []

#: What a press does, bound by `next_period`: the steps are declared and wired
#: below it, so they can't import it.
PRESSES: Final[list[Any]] = []


def buy_works(ctx: Any, record_id: Any, values: Any) -> Any:
    return PRESSES[0].buy_works(ctx, record_id, values)


#: Why nothing is said: no money ever came.
NO_PAYMENT: Final = "no payment came"


#: Gives back, right after the save that made it impossible, what was paid ahead.
CHECK_TASK: Final = "subscriptions.check_next_period"


def check_soon(db: Session, tenant_id: UUID, contract_id: UUID) -> None:
    """Call where a service's terms, plan, account or end change. Nothing is
    queued where nothing is paid ahead. The charge run stays behind it."""
    live = db.scalar(
        select(SubscriptionNextPeriod.id)
        .where(
            SubscriptionNextPeriod.tenant_id == tenant_id,
            SubscriptionNextPeriod.contract_id == contract_id,
            SubscriptionNextPeriod.state.in_(("waiting", "held")),
        )
        .limit(1)
    )
    if live is None:
        return
    enqueue_task(
        db,
        tenant_id=tenant_id,
        task=CHECK_TASK,
        args={"contract_id": str(contract_id)},
        dedupe_key=f"{CHECK_TASK}:{contract_id}",
    )


def offer_of(db: Session, line: SubscriptionContractLine) -> UUID | None:
    return db.scalar(
        select(OfferVersion.offer_id).where(
            OfferVersion.tenant_id == line.tenant_id,
            OfferVersion.id == line.offer_version_id,
        )
    )


def why_not_kept(
    db: Session,
    contract: SubscriptionContract,
    row: SubscriptionNextPeriod,
    line: SubscriptionContractLine | None,
) -> str | None:
    """Why the price and money no longer belong to ``line``; None: they do.
    Words a customer reads."""
    if str(contract.status) in ENDED:
        return "the service ended"
    if contract.billing_account_id != row.billing_account_id:
        return "the service moved to another account"
    if (
        line is None
        or line.quantity != row.quantity
        or offer_of(db, line) != row.offer_id
        # a higher price agreed since; a new list price is held to what was said
        or (
            line.price_source == PriceSource.agreed and line.unit_price > row.unit_price
        )
    ):
        return "the plan, price or quantity changed"
    return None


def release(
    ctx: ListContext,
    row: SubscriptionNextPeriod,
    state: str,
    why: str,
    *,
    right: str = RELEASE_RIGHT,
) -> bool:
    """End a live record and let its hold go. ``state``: used or given_back.
    False: it was ended meanwhile."""
    db, tenant_id = ctx.db, ctx.tenant_id
    lock_account(db, tenant_id, row.billing_account_id)
    # settling holds under the account's lock: read again behind it
    db.refresh(row, with_for_update=True)
    if row.state not in ("waiting", "held"):
        return False
    if row.state == "held" and row.hold_id is not None:
        release_next_period(
            db,
            TenantScope(tenant_id),
            row.billing_account_id,
            row.hold_id,
            key=f"next-period:{row.id}:release",
            at=ctx.now,
            right=right,
        )
    was_held = row.state == "held"
    row.state, row.why, row.ended_at = state, why[:120] or None, ctx.now
    db.flush()
    if was_held and state == "given_back" and why != NO_PAYMENT:
        for told in ON_GIVEN_BACK:
            told(db, row, why, ctx.now)
    return True


class _NotCharged(Exception):
    """The charge could not be made: the money stays held."""


def take_paid_ahead(
    ctx: ListContext,
    bought: SubscriptionNextPeriod,
    row: SubscriptionLineCharge,
    charge: Charge,
    as_of: datetime,
) -> NotCharged | None:
    """Keep the charge's row and ask this one charge before any other. The held
    money counts for it alone: short of it (VAT up), the charge waits like any
    other and the hold stays until the rest is there (D-755). None: asked; else
    why not, and nothing changed."""
    why = NotCharged.needs_a_look
    db = ctx.db
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
            lock_account(db, ctx.tenant_id, bought.billing_account_id)
            db.refresh(bought, with_for_update=True)
            if bought.state == "waiting":
                release(ctx, bought, "used", "")  # no money ever came
            elif bought.state != "held":
                raise _NotCharged  # ended meanwhile: the next run asks plainly
            request = Key("job", f"next:{bought.id}:{as_of.isoformat()}")
            (answer,) = ask_for_charges(ctx, [charge], request)
            if answer.state == "needs_a_look":
                raise _NotCharged
            if answer.state != "waiting":
                release(ctx, bought, "used", "")  # nothing where it was taken
    except _NotCharged:
        return why
    return None
