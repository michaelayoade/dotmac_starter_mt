"""The last day a signed contract gives a service, asked through what the
application binds. Nothing bound, or no contract: the service's own rule."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import STAFF, ListContext, Worked
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import EndReason, SubscriptionContract

#: ``(db, tenant_id, subscription_id, asked_on)``: an answer with ``last_day``,
#: or None.
_ASK: list[Callable[[Session, UUID, UUID, date], Any]] = []


def bind_contract_end(
    ask: Callable[[Session, UUID, UUID, date], Any] | None,
) -> None:
    _ASK[:] = [] if ask is None else [ask]


def contract_last_day(
    db: Session, tenant_id: UUID, subscription_id: UUID, asked_on: date
) -> date | None:
    held = _ASK[0](db, tenant_id, subscription_id, asked_on) if _ASK else None
    return None if held is None else held.last_day


def contract_warning(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What staff read before they end a service a contract still holds. It
    warns and never refuses: the reason they give stands in the history."""
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    signed = contract_last_day(ctx.db, ctx.tenant_id, UUID(record_id), today)
    held = values.get("last_day") or today
    chosen = held if isinstance(held, date) else date.fromisoformat(str(held))
    if signed is None or chosen >= signed:
        return Worked()
    return Worked(
        columns=("Before the contract's day", "Contract's last day"),
        rows=((f"Ends {chosen:%d %B %Y}", f"{signed:%d %B %Y}"),),
    )


def end_on_day(
    ctx: ListContext,
    subscription_ids: Sequence[UUID],
    day: date,
    *,
    reason: str,
    key: Key,
) -> dict[UUID, str]:
    """Set "End on a day" for each subscription listed, as whoever asks: staff
    by their own right, a customer by their own "Ask to end it" (on their own
    records only). Each stands alone: those refused come back with why, the
    others are set. Saved with the caller's save.

    ``take_back_end`` with the same key drops the ends set here where none was
    planned before."""
    refused: dict[UUID, str] = {}
    step = "end_on" if ctx.audience == STAFF else "ask_to_end"
    for subscription_id in dict.fromkeys(subscription_ids):
        try:
            with ctx.db.begin_nested():
                held = ctx.db.get(SubscriptionContract, subscription_id)
                own = held is not None and held.planned_step is None
                carry_out(
                    ctx,
                    SubscriptionContract,
                    step,
                    subscription_id,
                    key=Key(key.kind, f"{key.value}:{subscription_id}"),
                    reason=reason if step == "end_on" else "",
                    values={"last_day": day},
                )
                if own and held.planned_step == "end":
                    held.planned_key = f"{_mark(key)}{subscription_id}"
                    ctx.db.flush()
        except DomainError as error:
            refused[subscription_id] = str(error)
    return refused


def _mark(key: Key) -> str:
    return f"{key.kind}:{key.value}:"


def why_left(
    db: Session, tenant_id: UUID, customer_id: UUID
) -> list[tuple[UUID, date | None, str]]:
    """The customer's ended or ending services that keep a reason: (service,
    last day, reason), the latest first. For keeping customers."""
    rows = db.execute(
        select(
            SubscriptionContract.id,
            func.coalesce(
                SubscriptionContract.ended_on, SubscriptionContract.planned_on
            ),
            EndReason.name,
        )
        .join(EndReason, EndReason.id == SubscriptionContract.end_reason_id)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            EndReason.tenant_id == tenant_id,
            SubscriptionContract.customer_id == customer_id,
        )
        .order_by(SubscriptionContract.ended_on.desc().nullsfirst())
    ).all()
    return [(service, day, name) for service, day, name in rows]


class _LeavingReasons:
    """For ``customers.leaving_reasons``: ``why_left``, and whose right shows it."""

    right = "subscriptions.subscription.read"

    def reasons(
        self, db: Session, tenant_id: UUID, customer_id: UUID
    ) -> list[tuple[UUID, date | None, str]]:
        return why_left(db, tenant_id, customer_id)


LEAVING_REASONS = _LeavingReasons()


def take_back_end(ctx: ListContext, *, reason: str, key: Key) -> dict[UUID, str]:
    """Drop the ends that ``end_on_day`` set with this key, and no other: one a
    customer asked for, or one set again since, stays. Staff by "Keep it
    running"; a customer by their own "Withdraw". Returns those left, with why.
    Saved with the caller's save."""
    mine = ctx.db.scalars(
        select(SubscriptionContract.id)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.planned_key.startswith(_mark(key), autoescape=True),
        )
        .order_by(SubscriptionContract.id)
        .with_for_update()
    ).all()
    staff = ctx.audience == STAFF
    left: dict[UUID, str] = {}
    for subscription_id in mine:
        try:
            with ctx.db.begin_nested():
                carry_out(
                    ctx,
                    SubscriptionContract,
                    "keep_running" if staff else "withdraw_end",
                    subscription_id,
                    key=Key(key.kind, f"{key.value}:back:{subscription_id}"),
                    reason=reason if staff else "",
                )
        except DomainError as error:
            left[subscription_id] = str(error)
    return left


__all__ = [
    "bind_contract_end",
    "contract_last_day",
    "contract_warning",
    "end_on_day",
    "take_back_end",
    "why_left",
]
