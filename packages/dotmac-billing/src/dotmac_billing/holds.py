"""Money held on an account for one named thing that was paid and has no invoice
yet. Nothing is booked: the money stays unused money, and only that charge's
invoice may draw it. All holds together are never more than the free money.

Free money is the lower of the unused cash of the payments and the unused-money
lane, each less what is set aside. Every road that lowers it asks
``require_covered``; money the bank takes back lets holds go first and says so.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import hold_under_root
from dotmac_kernel.money import Money, currency
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import goodwill_holds, models
from dotmac_billing.errors import BillingRuleViolation

CHARGE: Final = "charge"
PAY_BACK: Final = "pay_back"
#: Held on a payer's account for one line of a payment for others.
FOR_OTHERS: Final = "for_others"
USED: Final = "used"
LET_GO: Final = "let_go"

#: ``(db, tenant_id, hold_id) -> None``: told in the same save when money the
#: bank took back let a hold go, by the module that holds for it.
ON_LET_GO: Final[list[Callable[[Session, UUID, UUID], None]]] = []


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldMoney:
    billing_account_id: UUID
    amount: Money
    why: str
    source_system: str
    source_kind: str
    source_fact_id: str
    source_fact_version: str
    held_from: datetime  # when the money was there


@dataclass(frozen=True, slots=True, kw_only=True)
class UseHeldMoney:
    billing_account_id: UUID
    hold_id: UUID
    document_id: UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseHeldMoney:
    billing_account_id: UUID
    hold_id: UUID
    #: The module whose charge it is asks, so it needs no telling.
    asked_by_holder: bool = False


def open_holds(db: Session, scope: Any, account_id: UUID) -> list[Any]:
    """The account's holds still standing, the latest paid first."""
    if not isinstance(scope, TenantScope):
        return []
    hold = models.FundingHold
    return list(
        db.scalars(
            select(hold)
            .where(
                hold.tenant_id == scope.tenant_id,
                hold.billing_account_id == account_id,
                hold.ended_at.is_(None),
            )
            .order_by(hold.held_from.desc(), hold.id)
        )
    )


def held_total(db: Session, scope: Any, account_id: UUID) -> Decimal:
    return sum(
        (Decimal(row.amount) for row in open_holds(db, scope, account_id)), Decimal(0)
    )


def hold_amount(db: Session, *, scope: TenantScope, hold_id: UUID) -> Money | None:
    """What a standing hold holds."""
    hold = models.FundingHold
    row = db.scalar(
        select(hold).where(
            hold.tenant_id == scope.tenant_id,
            hold.id == hold_id,
            hold.ended_at.is_(None),
        )
    )
    return None if row is None else Money.of(row.amount, currency(row.currency))


def _before_holds(db: Session, scope: TenantScope, account_id: UUID) -> Decimal:
    from dotmac_billing.earmark_contracts import GetFundingAvailabilityV1
    from dotmac_billing.earmarks import get_funding_availability
    from dotmac_billing.passing import unused_on_parts

    funds = get_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )
    effect = models.PostingEffect
    lane = Decimal(
        db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == scope.tenant_id,
                effect.billing_account_id == account_id,
                effect.lane == "available_credit",
            )
        )
    )
    # A reversed payment whose money was used is counted over the whole
    # account, so the two can differ: the lower one is free.
    lane -= unused_on_parts(db, scope, account_id)
    return min(funds.posted.amount, lane) - funds.held.amount


def free_money(db: Session, *, scope: TenantScope, account_id: UUID) -> Decimal:
    """Unused money that is neither set aside nor held."""
    free = _before_holds(db, scope, account_id) - held_total(db, scope, account_id)
    return max(free, Decimal(0))


def require_covered(db: Session, scope: Any, account_id: UUID) -> None:
    """Refuse what would leave less free money than is held."""
    holds = open_holds(db, scope, account_id)
    if not holds:
        return
    held = sum((Decimal(row.amount) for row in holds), Decimal(0))
    if _before_holds(db, scope, account_id) >= held:
        return
    named = ", ".join(f"{row.source_kind} {row.source_fact_id}" for row in holds)
    raise BillingRuleViolation(
        "money_held", f"{held} {holds[0].currency} is held for {named}"
    )


def _end(db: Session, row: Any, how: str, document_id: UUID | None = None) -> None:
    hold_under_root(db, [row])
    row.ended_at = func.now()
    row.ended_how = how
    row.document_id = document_id
    db.flush()


def let_go_for_shortage(
    db: Session, scope: Any, account_id: UUID, lowering: Decimal
) -> None:
    """Before money the bank took back is booked: let go only as many holds as
    will be short, the latest paid first. Other money covering it lets none go."""
    holds = open_holds(db, scope, account_id)
    if not holds:
        return
    free = _before_holds(db, scope, account_id) - lowering
    held = sum((Decimal(row.amount) for row in holds), Decimal(0))
    for row in holds:
        if free >= held:
            return
        _end(db, row, LET_GO)
        _let_go_goodwill(db, scope, row)
        held -= Decimal(row.amount)
        for told in ON_LET_GO:
            told(db, scope.tenant_id, row.id)


_CHARGE_NAME: Final = (
    "source_system",
    "source_kind",
    "source_fact_id",
    "source_fact_version",
)


def _let_go_goodwill(db: Session, scope: TenantScope, row: Any) -> None:
    """What let the money go lets the goodwill kept for the same charge go."""
    for other in goodwill_holds.open_goodwill_holds(db, scope, row.billing_account_id):
        if all(getattr(other, n) == getattr(row, n) for n in _CHARGE_NAME):
            goodwill_holds.end(db, other, LET_GO)


def let_go_of_the_charge(db: Session, scope: TenantScope, goodwill: Any) -> None:
    """Kept goodwill was let go by somebody else than the charge's owner: the
    money held for the same charge goes too, and the owner is told."""
    for row in open_holds(db, scope, goodwill.billing_account_id):
        if all(getattr(row, n) == getattr(goodwill, n) for n in _CHARGE_NAME):
            _end(db, row, LET_GO)
            for told in ON_LET_GO:
                told(db, scope.tenant_id, row.id)
    for told in ON_LET_GO:
        told(db, scope.tenant_id, goodwill.id)


def _locked(db: Session, scope: TenantScope, account_id: UUID) -> Any:
    account = models.BillingAccount
    found = db.scalar(
        select(account)
        .where(account.tenant_id == scope.tenant_id, account.id == account_id)
        .with_for_update()
    )
    if found is None:
        raise BillingRuleViolation("not_found", "billing account was not found")
    return found


def _standing(db: Session, scope: TenantScope, account_id: UUID, hold_id: UUID) -> Any:
    hold = models.FundingHold
    found = db.scalar(
        select(hold).where(
            hold.tenant_id == scope.tenant_id,
            hold.billing_account_id == account_id,
            hold.id == hold_id,
        )
    )
    if found is None:
        raise BillingRuleViolation("not_found", "that hold was not found")
    return found


def hold_money(db: Session, scope: TenantScope, command: HoldMoney) -> Any:
    account = _locked(db, scope, command.billing_account_id)
    if command.amount.currency != currency(account.currency):
        raise BillingRuleViolation("currency_mismatch", "another currency")
    amount = command.amount.amount
    free = free_money(db, scope=scope, account_id=account.id)
    if amount <= 0 or amount > free:
        raise BillingRuleViolation(
            "hold_exceeds_free", "more than the account's free money"
        )
    row = models.FundingHold(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        billing_account_id=account.id,
        currency=account.currency,
        minor_units=account.minor_units,
        amount=amount,
        why=command.why,
        source_system=command.source_system,
        source_kind=command.source_kind,
        source_fact_id=command.source_fact_id,
        source_fact_version=command.source_fact_version,
        held_from=command.held_from,
    )
    db.add(row)
    db.flush()
    return row


def use_hold(db: Session, scope: TenantScope, command: UseHeldMoney) -> Any:
    """The invoice of exactly the held charge takes the money: without this
    check, ending a hold would be a way round it for any invoice."""
    from dotmac_billing.charge_queries import get_billed_charge

    _locked(db, scope, command.billing_account_id)
    row = _standing(db, scope, command.billing_account_id, command.hold_id)
    if row.ended_at is not None:
        raise BillingRuleViolation("hold_ended", "that hold has ended")
    billed = get_billed_charge(
        db,
        scope=scope,
        source_system=row.source_system,
        source_kind=row.source_kind,
        source_fact_id=row.source_fact_id,
        source_fact_version=row.source_fact_version,
    )
    if billed is None or billed.invoice_id != command.document_id:
        raise BillingRuleViolation(
            "hold_other_invoice", "that invoice is not for the held charge"
        )
    _end(db, row, USED, command.document_id)
    return row


def release_hold(db: Session, scope: TenantScope, command: ReleaseHeldMoney) -> Any:
    _locked(db, scope, command.billing_account_id)
    row = _standing(db, scope, command.billing_account_id, command.hold_id)
    if row.ended_at is None:
        _end(db, row, LET_GO)
        if not command.asked_by_holder:
            _let_go_goodwill(db, scope, row)
            for told in ON_LET_GO:
                told(db, scope.tenant_id, row.id)
    return row


__all__ = [
    "CHARGE",
    "FOR_OTHERS",
    "ON_LET_GO",
    "PAY_BACK",
    "HoldMoney",
    "ReleaseHeldMoney",
    "UseHeldMoney",
    "free_money",
    "held_total",
    "hold_money",
    "open_holds",
    "release_hold",
    "require_covered",
    "use_hold",
]
