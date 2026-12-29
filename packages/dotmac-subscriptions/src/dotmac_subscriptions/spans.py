"""When each customer's services ran, read from the services themselves."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_subscriptions.charges import _asked, line_state
from dotmac_subscriptions.models import (
    EndReason,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.rows import said_row
from dotmac_subscriptions.statuses import (
    ENDED,
    Cause,
    SubscriptionStatus,
    causes_of,
)

__all__ = ["Services", "Span", "services_of"]


@dataclass(frozen=True)
class Span:
    """One service that started."""

    ref: UUID
    started_on: date
    #: Empty: no last day.
    ended_on: date | None
    #: Ended for good.
    over: bool
    #: It ran out and was not renewed; never a debt.
    lapsed: bool
    #: Another customer's service took its place.
    handed_over: bool
    #: It took the place of another customer's service.
    taken_over: bool
    plan_id: UUID | None
    reason: str
    #: Prepaid, what was asked last is not paid: the last paid day.
    paid_to: date | None = None
    #: Prepaid and paid: the first day of the latest paid period.
    paid_from: date | None = None

    def runs(self, on: date) -> bool:
        if self.ended_on is None:
            return not self.over
        return self.ended_on > on


@dataclass(frozen=True)
class Services:
    spans: tuple[Span, ...]
    #: The day each service sold and still waiting to start was made.
    waiting: tuple[date, ...]


def _plans(db: Session, tenant_id: UUID) -> dict[UUID, UUID]:
    rows = db.execute(
        select(SubscriptionContractVersion.contract_id, OfferVersion.offer_id)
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
        .join(
            OfferVersion,
            OfferVersion.id == SubscriptionContractLine.offer_version_id,
        )
        .where(SubscriptionContractVersion.tenant_id == tenant_id)
        # the newest version is read last and stands
        .order_by(SubscriptionContractVersion.version)
    )
    return dict(rows.tuples().all())


#: Off for a reason that is not money: nothing is read into what is unpaid.
_HELD: Final = frozenset(
    {Cause.holiday.value, Cause.technical.value, Cause.billing_not_approved.value}
)


def _paid(
    db: Session, tenant_id: UUID, contract: SubscriptionContract
) -> tuple[date | None, date | None]:
    """``(paid_to, paid_from)`` of a prepaid service that has not ended. A pause
    or a move is neither: paused days move on, and a move keeps the service."""
    if str(contract.status) not in ("active", "blocked", "suspended") or (
        causes_of(contract.causes) & _HELD
    ):
        return None, None
    lines = db.scalars(
        select(SubscriptionContractLine.contract_line_key)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract.id,
        )
        .distinct()
    )
    last_days: list[date] = []
    for line_key in lines:
        # a said day is nothing paid here
        history = [r for r in _asked(db, tenant_id, line_key) if not said_row(r)]
        if not history or history[-1].period_index is not None:
            continue  # nothing asked yet, or billed after use
        latest = line_state(db, tenant_id, history[-1])
        if latest is None or latest.state == "withdrawn":
            continue
        # paid with its invoice still waiting reads like this too: not judged
        if latest.state == "needs_a_look":
            return None, None
        for row in reversed(history):
            state = line_state(db, tenant_id, row)
            if state is not None and state.state == "needs_a_look":
                return None, None
            if state is None or state.state != "paid" or not state.ends_at:
                continue
            if latest.state == "paid":
                return None, company_day(db, tenant_id, state.starts_at)
            until = state.ends_at + timedelta(days=row.moved_days, seconds=-1)
            last_days.append(company_day(db, tenant_id, until))
            break
    return max(last_days, default=None), None


def services_of(db: Session, tenant_id: UUID) -> dict[UUID, Services]:
    """Each customer's services. One cancelled before it started is nobody's
    time with us."""
    contracts = db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.customer_id.is_not(None),
        )
    ).all()
    owner = {row.id: row.customer_id for row in contracts}
    #: replaced service -> the one in its place. One that ended without ever
    #: starting replaced nothing; one that ran and ended did.
    replacement = {
        row.replaces_id: row
        for row in contracts
        if row.replaces_id is not None
        and not (row.started_on is None and str(row.status) in ENDED)
    }

    def another(customer_id: UUID, other: UUID | None) -> bool:
        return other is not None and other != customer_id

    reasons = dict(
        db.execute(
            select(EndReason.id, EndReason.name).where(EndReason.tenant_id == tenant_id)
        ).all()
    )
    plans = _plans(db, tenant_id)
    spans: dict[UUID, list[Span]] = {}
    waiting: dict[UUID, list[date]] = {}
    for row in contracts:
        if row.started_on is None:
            if row.status == SubscriptionStatus.waiting and row.ended_on is None:
                made = company_day(db, tenant_id, row.created_at)
                waiting.setdefault(row.customer_id, []).append(made)
                # one sold to take another over holds that customer's loss off too
                before = owner.get(row.replaces_id)
                if another(row.customer_id, before):
                    waiting.setdefault(before, []).append(made)
            continue
        ended_on = row.ended_on
        if ended_on is not None:  # a last day before the first counts as the first
            ended_on = max(ended_on, row.started_on)
        next_ = replacement.get(row.id)
        paid_to, paid_from = (
            (None, None) if ended_on is not None else _paid(db, tenant_id, row)
        )
        spans.setdefault(row.customer_id, []).append(
            Span(
                ref=row.id,
                started_on=row.started_on,
                ended_on=ended_on,
                over=str(row.status) in ENDED,
                lapsed=row.status == SubscriptionStatus.expired,
                # only once the new holder's service has started
                handed_over=next_ is not None
                and next_.started_on is not None
                and another(row.customer_id, next_.customer_id),
                taken_over=another(row.customer_id, owner.get(row.replaces_id)),
                plan_id=plans.get(row.id),
                reason=reasons.get(row.end_reason_id, ""),
                paid_to=paid_to,
                paid_from=paid_from,
            )
        )
    return {
        customer: Services(tuple(own), tuple(waiting.get(customer, ())))
        for customer, own in spans.items()
    }
