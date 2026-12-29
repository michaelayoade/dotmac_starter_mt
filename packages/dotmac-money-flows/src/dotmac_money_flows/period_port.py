"""A prepaid customer pays ahead for one next period.

This module knows no period: the module that owns it answers through a point of
its own. The money is added by the usual road, for a target of its own, and is
held in the save that books it until the period is charged.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_billing import HoldMoney, ReleaseHeldMoney, free_money, open_holds
from dotmac_kernel.access_links import LinkDone, LinkRefused
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.money import Money
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_payments import confirmed_ids, open_asks
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows._billing_road import run_billing
from dotmac_money_flows.models import SettleInstance

NEXT_TARGET: Final = "next:"
PERIOD_POINT: Final = "money_flows.next_periods"
_WHY: Final = "next_period"
_OFF: Final = LocalizedText(
    "money_flows.next_period.off", "Adding money is not offered"
)

#: ``(db, tenant_id, account_id, period_id, amount, address)``
_Asking = Callable[[Session, UUID, UUID, UUID, Money, str], LinkDone]
#: Set by the customers' own payments when composed; they need the integrator,
#: this module doesn't.
_asking: list[_Asking] = []


def bind_period_asking(asking: _Asking) -> None:
    _asking[:] = [asking]


@dataclass(frozen=True)
class PeriodOwed:
    billing_account_id: UUID
    #: With tax, as said at the press.
    total: Money
    #: False once it is held, used or given back: money then stays unused.
    waiting: bool
    #: The key of the charge that is to come.
    key: Any


class PeriodOwner(Protocol):
    def account(self, db: Session, tenant_id: UUID, period_id: UUID) -> UUID | None: ...

    def owed(self, db: Session, tenant_id: UUID, period_id: UUID) -> PeriodOwed | None:
        """Locks the period's record until the save ends."""
        ...

    def held(
        self, db: Session, tenant_id: UUID, period_id: UUID, hold_id: UUID
    ) -> None: ...

    def not_held(self, db: Session, tenant_id: UUID, period_id: UUID) -> None:
        """Money came for this period and could not be held: it stays unused,
        and the owner says so to the customer."""
        ...

    def let_go(self, db: Session, tenant_id: UUID, hold_id: UUID) -> None:
        """Somebody else let the hold go: the money did not stay."""
        ...

    def used(self, db: Session, tenant_id: UUID, hold_id: UUID) -> None:
        """The charge of the period took the held money."""
        ...

    def still_held(self, db: Session, tenant_id: UUID) -> Sequence[tuple[UUID, UUID]]:
        """``(account, hold)`` of each record that says its money is held."""
        ...


def period_owner() -> PeriodOwner | None:
    try:
        found = active_contributions(PERIOD_POINT)
    except ContributionError:
        return None
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


def not_passed_on(db: Session, tenant_id: UUID, owner: PeriodOwner) -> list[UUID]:
    """The holds ``owner`` still calls held that billing no longer holds: it was
    switched off, or its answer failed, when they were let go (D-2110). Every
    other end of such a hold is written on the record in the same save."""
    scope = TenantScope(tenant_id)
    return [
        hold_id
        for account_id, hold_id in owner.still_held(db, tenant_id)
        if hold_id not in {hold.id for hold in open_holds(db, scope, account_id)}
    ]


def paid_ahead(
    db: Session, scope: TenantScope, account_id: UUID, key: Any
) -> tuple[UUID, Decimal] | None:
    """``(hold, amount)`` of the money paid ahead for the period this very charge
    bills, where the charge waits for more (D-755). It counts for this charge and
    for no other."""
    for hold in open_holds(db, scope, account_id):
        if hold.why == _WHY and (
            hold.source_system,
            hold.source_kind,
            hold.source_fact_id,
            hold.source_fact_version,
        ) == (
            key.source_system,
            key.source_kind,
            key.source_fact_id,
            key.source_fact_version,
        ):
            return hold.id, Decimal(hold.amount)
    return None


def ask_for_next_period(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    period_id: UUID,
    amount: Money,
    address: str,
) -> LinkDone:
    """Money for one period paid ahead, by the road money is added by. Refused
    where this app takes no payments online."""
    if not _asking:
        raise LinkRefused(_OFF)
    return _asking[0](db, tenant_id, account_id, period_id, amount, address)


def next_period_asked(db: Session, tenant_id: UUID, period_id: UUID) -> bool:
    """Whether money for this period may still come in: an ask is open, or the
    bank has confirmed a payment that is not booked yet."""
    scope = TenantScope(tenant_id)
    target = f"{NEXT_TARGET}{period_id}"
    if open_asks(db, scope=scope, target_reference=target):
        return True
    confirmed = confirmed_ids(db, scope=scope, target_reference=target)
    if not confirmed:
        return False
    booked = db.scalars(
        select(SettleInstance.confirmation_id).where(
            SettleInstance.tenant_id == tenant_id,
            SettleInstance.confirmation_id.in_(confirmed),
        )
    )
    return bool(set(confirmed) - set(booked))


def free_to_hold(db: Session, scope: TenantScope, account_id: UUID) -> Decimal:
    """What a hold may take at this moment."""
    return free_money(db, scope=scope, account_id=account_id)


def hold_next_period(
    db: Session,
    scope: TenantScope,
    owed: PeriodOwed,
    *,
    key: str,
    at: datetime,
    right: str = "",
) -> UUID:
    return run_billing(
        db,
        scope,
        "billing.funding.hold",
        HoldMoney(
            billing_account_id=owed.billing_account_id,
            amount=owed.total,
            why=_WHY,
            source_system=owed.key.source_system,
            source_kind=owed.key.source_kind,
            source_fact_id=owed.key.source_fact_id,
            source_fact_version=owed.key.source_fact_version,
            held_from=at,
        ),
        key=key,
        at=at,
        right=right,
    )


def release_next_period(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    hold_id: UUID,
    *,
    key: str,
    at: datetime,
    right: str = "",
) -> None:
    run_billing(
        db,
        scope,
        "billing.funding.release",
        ReleaseHeldMoney(
            billing_account_id=account_id, hold_id=hold_id, asked_by_holder=True
        ),
        key=key,
        at=at,
        right=right,
    )


__all__ = [
    "NEXT_TARGET",
    "PERIOD_POINT",
    "PeriodOwed",
    "PeriodOwner",
    "ask_for_next_period",
    "bind_period_asking",
    "free_to_hold",
    "hold_next_period",
    "next_period_asked",
    "not_passed_on",
    "paid_ahead",
    "period_owner",
    "release_next_period",
]
