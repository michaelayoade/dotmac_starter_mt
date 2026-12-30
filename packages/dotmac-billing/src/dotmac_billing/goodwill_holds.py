"""Goodwill kept for one named charge that was paid and has no invoice yet.

Money is held by ``holds``; this is the same for goodwill, apart from it, since
goodwill is no money. Nothing is booked: the goodwill stays unused, and only
that charge's invoice may take it. All that is kept on an account is never more
than its loose goodwill, so using it, taking it back and another charge leave
it where it is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import hold_under_root
from dotmac_kernel.money import Money, currency
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.errors import BillingRuleViolation

_NAME = ("source_system", "source_kind", "source_fact_id", "source_fact_version")


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldGoodwill:
    billing_account_id: UUID
    amount: Money
    source_system: str
    source_kind: str
    source_fact_id: str
    source_fact_version: str
    held_from: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class UseHeldGoodwill:
    billing_account_id: UUID
    hold_id: UUID
    document_id: UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseHeldGoodwill:
    billing_account_id: UUID
    hold_id: UUID
    #: The module whose charge it is asks, so it needs no telling.
    asked_by_holder: bool = False


def open_goodwill_holds(db: Session, scope: Any, account_id: UUID) -> list[Any]:
    if not isinstance(scope, TenantScope):
        return []
    hold = models.GoodwillHold
    return list(
        db.scalars(
            select(hold)
            .where(
                hold.tenant_id == scope.tenant_id,
                hold.billing_account_id == account_id,
                hold.ended_at.is_(None),
            )
            .order_by(hold.held_from, hold.id)
        )
    )


def _charged_on(db: Session, scope: TenantScope, document_id: UUID) -> set[tuple]:
    """The charges an invoice bills, issued or being issued."""
    line, charge = models.DocumentLine, models.RatedObligation
    rows = db.execute(
        select(*(getattr(charge, name) for name in _NAME))
        .join(line, line.obligation_id == charge.id)
        .where(charge.tenant_id == scope.tenant_id, line.document_id == document_id)
    )
    return {tuple(row) for row in rows}


def goodwill_held(
    db: Session, scope: Any, account_id: UUID, *, for_invoice: UUID | None = None
) -> Decimal:
    """Goodwill kept on the account for charges; ``for_invoice``: leaving out
    what is kept for the charges of that invoice."""
    rows = open_goodwill_holds(db, scope, account_id)
    if rows and for_invoice is not None:
        own = _charged_on(db, scope, for_invoice)
        rows = [r for r in rows if tuple(getattr(r, n) for n in _NAME) not in own]
    return sum((Decimal(row.amount) for row in rows), Decimal(0))


def goodwill_hold_amount(db: Session, *, scope: TenantScope, hold_id: UUID) -> Decimal:
    """What a standing hold of goodwill keeps; 0 once it has ended."""
    hold = models.GoodwillHold
    found = db.scalar(
        select(hold.amount).where(
            hold.tenant_id == scope.tenant_id,
            hold.id == hold_id,
            hold.ended_at.is_(None),
        )
    )
    return Decimal(0) if found is None else Decimal(found)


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
    hold = models.GoodwillHold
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


def end(db: Session, row: Any, how: str, document_id: UUID | None = None) -> None:
    hold_under_root(db, [row])
    row.ended_at = func.now()
    row.ended_how = how
    row.document_id = document_id
    db.flush()


def hold_goodwill(db: Session, scope: TenantScope, command: HoldGoodwill) -> Any:
    from dotmac_billing.by_hand import loose_goodwill  # it imports this file

    account = _locked(db, scope, command.billing_account_id)
    if command.amount.currency != currency(account.currency):
        raise BillingRuleViolation("currency_mismatch", "another currency")
    amount = command.amount.amount
    loose = loose_goodwill(  # what is kept already is left out
        db, scope=scope, billing_account_id=account.id, currency=account.currency
    )
    if amount <= 0 or amount > sum((one.available for one in loose), Decimal(0)):
        raise BillingRuleViolation(
            "hold_exceeds_free", "more than the account's unused goodwill"
        )
    row = models.GoodwillHold(
        id=uuid4(),
        tenant_id=scope.tenant_id,
        billing_account_id=account.id,
        currency=account.currency,
        minor_units=account.minor_units,
        amount=amount,
        held_from=command.held_from,
        **{name: getattr(command, name) for name in _NAME},
    )
    db.add(row)
    db.flush()
    return row


def use_held_goodwill(db: Session, scope: TenantScope, command: UseHeldGoodwill) -> Any:
    """The invoice of exactly the held charge: from then on the goodwill goes on
    it by the ordinary use."""
    from dotmac_billing.charge_queries import get_billed_charge

    _locked(db, scope, command.billing_account_id)
    row = _standing(db, scope, command.billing_account_id, command.hold_id)
    if row.ended_at is not None:
        raise BillingRuleViolation("hold_ended", "that hold has ended")
    billed = get_billed_charge(
        db, scope=scope, **{name: getattr(row, name) for name in _NAME}
    )
    if billed is None or billed.invoice_id != command.document_id:
        raise BillingRuleViolation(
            "hold_other_invoice", "that invoice is not for the held charge"
        )
    end(db, row, "used", command.document_id)
    return row


def release_held_goodwill(
    db: Session, scope: TenantScope, command: ReleaseHeldGoodwill
) -> Any:
    from dotmac_billing import holds

    _locked(db, scope, command.billing_account_id)
    row = _standing(db, scope, command.billing_account_id, command.hold_id)
    if row.ended_at is None:
        end(db, row, "let_go")
        if not command.asked_by_holder:
            holds.let_go_of_the_charge(db, scope, row)
    return row


__all__ = [
    "HoldGoodwill",
    "ReleaseHeldGoodwill",
    "UseHeldGoodwill",
    "end",
    "goodwill_held",
    "goodwill_hold_amount",
    "hold_goodwill",
    "open_goodwill_holds",
    "release_held_goodwill",
    "use_held_goodwill",
]
