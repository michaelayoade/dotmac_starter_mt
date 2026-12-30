"""This module's part of "what waits for me": the services whose next period a
person has to move on. Nobody holds them, so they are "not taken" for who has
the right to say the day."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.waiting import (
    FREE,
    LIMIT,
    MyTeam,
    WorkItem,
    WorkRows,
)
from sqlalchemy import or_, select

from dotmac_subscriptions.bill_on import waiting
from dotmac_subscriptions.charges import _asked, line_state, newest_of_its_line
from dotmac_subscriptions.definitions import BILL_ON_RIGHT, SUSPEND
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionLineCharge,
    SubscriptionNextPeriod,
    SubscriptionPlanChange,
)
from dotmac_subscriptions.money import stops_unheard
from dotmac_subscriptions.plan_change import paid_late
from dotmac_subscriptions.settings import UNREACHED_DAYS
from dotmac_subscriptions.statuses import ENDED, PREPAID_CHARGED
from dotmac_subscriptions.upgrade_back import bounced_unpaid


def _unreached(ctx: ListContext) -> list[tuple[Any, Any]]:
    """Running prepaid services whose stop waits: the customer has not been told
    for the set days."""
    days = int(
        str(
            resolve_value(
                ctx.db,
                UNREACHED_DAYS.domain,
                UNREACHED_DAYS.key,
                tenant_id=ctx.tenant_id,
            )
        )
    )
    found = [
        (contract, asked)
        for contract, asked in ctx.db.execute(
            select(SubscriptionContract, SubscriptionLineCharge.bounce_asked_at)
            .join(
                SubscriptionLineCharge,
                SubscriptionLineCharge.contract_id == SubscriptionContract.id,
            )
            .where(
                SubscriptionContract.tenant_id == ctx.tenant_id,
                SubscriptionContract.status.in_(PREPAID_CHARGED),
                SubscriptionLineCharge.tenant_id == ctx.tenant_id,
                SubscriptionLineCharge.bounce_asked_at
                <= ctx.now - timedelta(days=days),
                SubscriptionLineCharge.bounce_told_at.is_(None),
                or_(
                    SubscriptionLineCharge.bounce_decided_at.is_(None),
                    SubscriptionLineCharge.bounce_decided_at
                    < SubscriptionLineCharge.bounce_asked_at,
                ),
                newest_of_its_line(),
            )
            .limit(LIMIT)
        )
    ]
    # and those whose notice of an unpaid period reached nobody
    unheard: dict[UUID, datetime] = {}
    for ref, since in stops_unheard(ctx.db, ctx.tenant_id).items():
        if since > ctx.now - timedelta(days=days):
            continue
        try:
            unheard[UUID(ref)] = since
        except ValueError:
            continue
    if unheard:
        found.extend(
            (contract, unheard[contract.id])
            for contract in ctx.db.scalars(
                select(SubscriptionContract)
                .where(
                    SubscriptionContract.tenant_id == ctx.tenant_id,
                    SubscriptionContract.status.in_(PREPAID_CHARGED),
                    SubscriptionContract.id.in_(unheard),
                )
                .limit(LIMIT)
            )
        )
    return found


def _upgrades_unreached(ctx: ListContext) -> list[tuple[Any, Any]]:
    """Upgrades whose difference bounced and whose customer has not been told
    for the set days: nothing is taken back until they are."""
    days = int(
        str(
            resolve_value(
                ctx.db,
                UNREACHED_DAYS.domain,
                UNREACHED_DAYS.key,
                tenant_id=ctx.tenant_id,
            )
        )
    )
    found = []
    for contract, change in ctx.db.execute(
        select(SubscriptionContract, SubscriptionPlanChange)
        .join(
            SubscriptionPlanChange,
            SubscriptionPlanChange.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.status.not_in(ENDED),
            SubscriptionPlanChange.tenant_id == ctx.tenant_id,
            SubscriptionPlanChange.state == "applied",
            SubscriptionPlanChange.back_on.is_not(None),
            SubscriptionPlanChange.back_told_at.is_(None),
            SubscriptionPlanChange.period_ends_at > ctx.now,
        )
        .limit(LIMIT)
    ):
        bounced = bounced_unpaid(ctx.db, ctx.tenant_id, change)
        if bounced is not None and bounced <= ctx.now - timedelta(days=days):
            found.append((contract, bounced))
    return found


def _held_past_their_day(ctx: ListContext) -> list[tuple[Any, str, Any]]:
    """Money paid ahead that is still held after its day, where the last run
    said why it charged nothing (charging off, no VAT category, short)."""
    found = []
    for contract, row in ctx.db.execute(
        select(SubscriptionContract, SubscriptionNextPeriod)
        .join(
            SubscriptionNextPeriod,
            SubscriptionNextPeriod.contract_id == SubscriptionContract.id,
        )
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.not_charged.is_not(None),
            SubscriptionNextPeriod.tenant_id == ctx.tenant_id,
            SubscriptionNextPeriod.state == "held",
        )
        .limit(LIMIT)
    ):
        history = _asked(ctx.db, ctx.tenant_id, row.line_key)
        if not history:
            continue
        state = line_state(ctx.db, ctx.tenant_id, history[-1])
        if state is None or state.ends_at is None:
            continue
        day = state.ends_at + timedelta(days=history[-1].moved_days)
        if day <= ctx.now:
            found.append((contract, "paid ahead, its day passed, not charged", day))
    return found


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """The kernel checks the right and leaves out what the person doesn't see."""
    if view != FREE:
        return []
    left = (
        _held_past_their_day(ctx)
        + [
            (contract, row.credit_why or "credited", row.credit_at)
            for contract, row in waiting(ctx.db, ctx.tenant_id)
        ]
        + [
            (contract, "paid after the upgrade had stopped waiting", change.changed_at)
            for contract, change in paid_late(ctx.db, ctx.tenant_id, ctx.now)
        ]
        + [
            (
                contract,
                "money went back and its part is not known: nothing more is asked",
                contract.bounce_waits_since,
            )
            for contract in ctx.db.scalars(
                select(SubscriptionContract)
                .where(
                    SubscriptionContract.tenant_id == ctx.tenant_id,
                    SubscriptionContract.bounce_waits_since.is_not(None),
                )
                .limit(LIMIT)
            )
        ]
    )
    return _items("subscriptions.left", view, left)


def _unreached_work(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """Its own provider: deciding it stops a service, so it needs that right."""
    if view != FREE:
        return []
    why = "stop waits, customer not reached: decide"
    unpaid = "upgrade not paid, customer not reached"
    return _items(
        "subscriptions.unreached",
        view,
        [(contract, why, since) for contract, since in _unreached(ctx)]
        + [(contract, unpaid, since) for contract, since in _upgrades_unreached(ctx)],
    )


def _items(source: str, view: str, left: list[tuple[Any, str, Any]]) -> list[WorkItem]:
    kind = SubscriptionContract.__kind__
    found: dict[UUID, WorkItem] = {}
    for contract, why, since in left:
        if contract.id in found:
            continue
        name = contract.service_number or contract.description or ""
        found[contract.id] = WorkItem(
            source=source,
            record_id=str(contract.id),
            title=f"{name}: {why}",
            kind=kind.name,
            held=view,
            href=page_of(str(contract.id), kind=kind.code),
            since=since,
        )
        if len(found) == LIMIT:
            break
    return list(found.values())


LEFT_WORK: Final = WorkRows(
    "subscriptions.left", _rows, model=SubscriptionContract, right=BILL_ON_RIGHT
)
UNREACHED_WORK: Final = WorkRows(
    "subscriptions.unreached",
    _unreached_work,
    model=SubscriptionContract,
    right=SUSPEND,
)

__all__ = ["LEFT_WORK", "UNREACHED_WORK"]
