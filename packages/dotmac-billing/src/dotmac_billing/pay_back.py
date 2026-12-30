"""Paying a customer's unused money back, in billing's books: two steps.

Asked: the credit leaves the account at once, into what is owed to be paid
back. Paid: recorded only once the money is really gone, against the bank
account that paid. Cancelled: the first step reversed. Returned by the bank:
the second step alone reversed. Billing keeps each step; who asked, to which
account and under whose name is the asking module's.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import holds, models, passing
from dotmac_billing.commands import ReversePostingGroupCommand
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.posting_store import PayBackLine, ProjectionHint

ASKED: Final = "asked"
PAID: Final = "paid"
#: Taken by a provider or a bank although paid back already.
OWED: Final = "owed"
LOSS: Final = "loss"
#: Money recorded by hand can't be taken back by a card's owner.
_AT_ONCE: Final = frozenset({"by_hand"})

#: ``(db, tenant_id, request_ref, settlement_id) -> bool``: told in the same
#: save when a payment bounced. True: the money of the request may already be on
#: its way, so only this payment's step is undone; False: the request stops.
ON_WITHDRAWN: Final[list[Callable[[Session, UUID, str, UUID], bool]]] = []
_BOUNCE: Final = "bounce:"

#: ``(db, tenant_id, settlement_id)``: told in the same save that no return of
#: this payment stands any more, so what a bounce marked is as before.
ON_RESTORED: Final[list[Callable[[Session, UUID, UUID], None]]] = []

#: ``(db, tenant_id, request_ref) -> bool``, reading only: sent or with the bank.
IS_OUT: Final[list[Callable[[Session, UUID, str], bool]]] = []


@dataclass(frozen=True, slots=True, kw_only=True)
class AskPayBack:
    billing_account_id: UUID
    settlement_id: UUID
    amount: Money
    request_ref: str
    occurred_at: datetime
    source_ref: str
    reason: str
    actor_ref: str
    #: An order's own money, set aside for that order only, goes back by the
    #: same two steps.
    of_order: tuple[str, str, str] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PayBackSent:
    billing_account_id: UUID
    asked_group_id: UUID
    cash_ref: str  # the ledger account of the bank account that paid
    occurred_at: datetime
    source_ref: str
    #: The bank paid although the payment it was asked from had bounced.
    after_bounce: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class PayBackReturned:
    billing_account_id: UUID
    paid_group_id: UUID
    occurred_at: datetime
    source_ref: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CancelPayBack:
    billing_account_id: UUID
    asked_group_id: UUID
    occurred_at: datetime
    source_ref: str


@dataclass(frozen=True, slots=True)
class PayablePayment:
    settlement_id: UUID
    free: Decimal
    paid_by: str  # "" means not known
    paid_by_name: str


@dataclass(frozen=True, slots=True)
class Payable:
    currency: str
    minor_units: int
    payments: tuple[PayablePayment, ...]  # oldest first
    #: Free money less what is open on invoices: the account's ceiling.
    ceiling: Decimal
    too_new: Decimal  # in payments that may still be taken back


def _lane(db: Session, scope: TenantScope, account_id: UUID, lane: str) -> Decimal:
    effect = models.PostingEffect
    return Decimal(
        db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == scope.tenant_id,
                effect.billing_account_id == account_id,
                effect.lane == lane,
            )
        )
    )


def payable(
    db: Session, *, scope: TenantScope, account_id: UUID, cleared_before: datetime
) -> Payable:
    """What of the account's money could go back, under its lock. Unused money
    of real payments only: never goodwill, imported opening credit, money set
    aside or held, and never more than is free after open invoices."""
    from dotmac_billing.earmarks import claim_on
    from dotmac_billing.service import (
        _settlement_has_active_backing,
        _settlement_used,
    )

    account = db.scalar(
        select(models.BillingAccount)
        .where(
            models.BillingAccount.tenant_id == scope.tenant_id,
            models.BillingAccount.id == account_id,
        )
        .with_for_update()
    )
    if account is None:
        raise BillingRuleViolation("not_found", "billing account was not found")
    seen = models.ConfirmedSettlement
    found: list[PayablePayment] = []
    too_new = Decimal(0)
    for row in db.scalars(
        select(seen)
        .where(seen.tenant_id == scope.tenant_id, seen.billing_account_id == account_id)
        .order_by(seen.occurred_at, seen.id)
    ):
        if row.currency != account.currency:
            continue
        if passing.is_part(row):
            continue  # it goes back to whoever paid, not to this customer
        if not _settlement_has_active_backing(db, scope=scope, settlement=row):
            continue
        free = Decimal(row.amount) - _settlement_used(
            db, scope=scope, settlement_id=row.id
        )
        if free <= 0 or claim_on(db, scope, row.id) is not None:
            continue
        if row.source_system not in _AT_ONCE and row.observed_at > cleared_before:
            too_new += free
            continue
        found.append(
            PayablePayment(row.id, free, row.paid_by or "", row.paid_by_name or "")
        )
    owed = max(_lane(db, scope, account_id, "receivable"), Decimal(0))
    ceiling = holds.free_money(db, scope=scope, account_id=account_id) - owed
    return Payable(
        account.currency,
        account.minor_units,
        tuple(found),
        max(ceiling, Decimal(0)),
        too_new,
    )


def _row(db: Session, scope: TenantScope, group_id: UUID, what: str) -> Any:
    kept = models.PayBackPosting
    found = db.scalar(
        select(kept).where(
            kept.tenant_id == scope.tenant_id,
            kept.posting_group_id == group_id,
            kept.what == what,
        )
    )
    if found is None:
        raise BillingRuleViolation("not_found", "no such step of paying back")
    return found


#: ``(name_of(db, tenant_id, customer_id) -> str | None, tell(db, tenant_id,
#: customer_id, what, values, key, account_id))``, filled by billing's customer
#: papers where billing is composed with customers.
HOLDER: Final[list[tuple[Callable[..., Any], Callable[..., None]]]] = []


def holder_name(db: Session, tenant_id: UUID, customer_id: UUID) -> str | None:
    return HOLDER[0][0](db, tenant_id, customer_id) if HOLDER else None


def tell_holder(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    what: str,  # "asked" | "sent"
    *,
    values: dict[str, str],
    key: str,
    account_id: UUID,
) -> None:
    """At the address already on record."""
    if HOLDER:
        HOLDER[0][1](db, tenant_id, customer_id, what, values, key, account_id)


def account_facts(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> tuple[str, UUID | None]:
    """An account's currency and the customer it belongs to."""
    account = models.BillingAccount
    row = db.execute(
        select(account.currency, account.customer_id).where(
            account.tenant_id == scope.tenant_id, account.id == account_id
        )
    ).first()
    if row is None:
        raise BillingRuleViolation("not_found", "billing account was not found")
    return row.currency, row.customer_id


def account_of_settlement(
    db: Session, *, scope: TenantScope, settlement_id: UUID
) -> UUID:
    seen = models.ConfirmedSettlement
    found = db.scalar(
        select(seen.billing_account_id).where(
            seen.tenant_id == scope.tenant_id, seen.id == settlement_id
        )
    )
    if found is None:
        raise BillingRuleViolation("not_found", "that payment was not found")
    return found


def _is_out(
    db: Session, scope: TenantScope, request_ref: str, lines: list[Any]
) -> bool:
    return any(
        standing_paid(db, scope, row.posting_group_id) is not None for row in lines
    ) or any(ask(db, scope.tenant_id, request_ref) for ask in IS_OUT)


def out_lines(db: Session, scope: Any, settlement_id: UUID) -> list[Any]:
    """The "asked" steps of this payment whose money is sent or with the bank."""
    if not isinstance(scope, TenantScope):
        return []
    kept = models.PayBackPosting
    return [
        row
        for row in _asked_lines(db, scope, kept.settlement_id == settlement_id)
        if _is_out(
            db,
            scope,
            row.request_ref,
            _asked_lines(db, scope, kept.request_ref == row.request_ref),
        )
    ]


def excess_rows(db: Session, scope: Any, *where: Any) -> list[Any]:
    """The "owed" and "loss" entries that stand."""
    if not isinstance(scope, TenantScope):
        return []
    kept = models.PayBackPosting
    return [
        row
        for row in db.scalars(
            select(kept)
            .where(
                kept.tenant_id == scope.tenant_id,
                kept.what.in_((OWED, LOSS)),
                *where,
            )
            .order_by(kept.posting_group_id)
        )
        if not reversed_already(db, scope, row.posting_group_id)
    ]


def owed_of(db: Session, scope: TenantScope, request_ref: str) -> Decimal:
    """What the customer owes because this request was paid out and the money it
    was asked from was taken back."""
    kept = models.PayBackPosting
    return sum(
        (
            Decimal(row.amount)
            for row in excess_rows(db, scope, kept.request_ref == request_ref)
            if row.what == OWED
        ),
        Decimal(0),
    )


def reversed_already(db: Session, scope: TenantScope, group_id: UUID) -> bool:
    group = models.PostingGroup
    return (
        db.scalar(
            select(group.id).where(
                group.tenant_id == scope.tenant_id,
                group.reverses_group_id == group_id,
            )
        )
        is not None
    )


def _bounce_reversed(db: Session, scope: TenantScope, group_id: UUID) -> Any:
    """The reversal a bounce made of this step, or None."""
    group = models.PostingGroup
    return db.scalar(
        select(group).where(
            group.tenant_id == scope.tenant_id,
            group.reverses_group_id == group_id,
            group.source_ref.startswith(_BOUNCE),
        )
    )


def _asked_lines(db: Session, scope: TenantScope, *where: Any) -> list[Any]:
    """The "asked" steps not undone, paid or not."""
    kept = models.PayBackPosting
    return [
        row
        for row in db.scalars(
            select(kept).where(
                kept.tenant_id == scope.tenant_id, kept.what == ASKED, *where
            )
        )
        if not reversed_already(db, scope, row.posting_group_id)
    ]


def asked_of(db: Session, scope: Any, settlement_id: UUID) -> Decimal:
    """What stands asked back of this payment; a bounce takes it too."""
    if not isinstance(scope, TenantScope):
        return Decimal(0)
    kept = models.PayBackPosting
    return sum(
        (
            Decimal(row.amount)
            for row in _asked_lines(db, scope, kept.settlement_id == settlement_id)
        ),
        Decimal(0),
    )


def standing_paid(db: Session, scope: TenantScope, asked_group_id: UUID) -> Any:
    """The "paid" step of this "asked" one that the bank has not returned."""
    kept = models.PayBackPosting
    for row in db.scalars(
        select(kept).where(
            kept.tenant_id == scope.tenant_id,
            kept.asked_group_id == asked_group_id,
            kept.what == PAID,
        )
    ):
        if not reversed_already(db, scope, row.posting_group_id):
            return row
    return None


def ask(db: Session, scope: TenantScope, command: AskPayBack, **ports: Any) -> Any:
    from dotmac_billing import money_back

    group_id = money_back.give_money_back(
        db,
        scope=scope,
        settlement_id=command.settlement_id,
        amount=command.amount,
        occurred_at=command.occurred_at,
        source_ref=command.source_ref,
        reason=command.reason,
        actor_ref=command.actor_ref,
        unused_only=True,
        may_free_set_aside=False,
        of_order=command.of_order,
        to_be_paid=PayBackLine(
            ASKED,
            command.amount.amount,
            command.request_ref,
            command.settlement_id,
        ),
        **ports,
    )
    return db.scalar(
        select(models.PostingGroup).where(
            models.PostingGroup.tenant_id == scope.tenant_id,
            models.PostingGroup.id == group_id,
        )
    )


def paid(db: Session, scope: TenantScope, command: PayBackSent) -> Any:
    """Only for money that is gone. The amount is what was asked."""
    from dotmac_billing import service

    asked = _row(db, scope, command.asked_group_id, ASKED)
    original = db.get(models.PostingGroup, command.asked_group_id)
    if asked.billing_account_id != command.billing_account_id or original is None:
        raise BillingRuleViolation("not_found", "no such step of paying back")
    bounced = (
        command.after_bounce
        and _bounce_reversed(db, scope, asked.posting_group_id) is not None
    )
    if not bounced and reversed_already(db, scope, asked.posting_group_id):
        raise BillingRuleViolation("pay_back_cancelled", "this is not owed any more")
    if standing_paid(db, scope, asked.posting_group_id) is not None:
        raise BillingRuleViolation("pay_back_paid", "this was paid already")
    settlement = db.get(models.ConfirmedSettlement, asked.settlement_id)
    if settlement is None or not (
        bounced
        or service._settlement_has_active_backing(
            db, scope=scope, settlement=settlement
        )
    ):
        raise BillingRuleViolation(
            "pay_back_payment_gone", "the payment was taken back"
        )
    if not command.cash_ref.strip():
        raise BillingRuleViolation("pay_back_no_account", "say which account paid")
    return service._post_group(
        db,
        scope=scope,
        account_id=asked.billing_account_id,
        kind="credit_paid_back",
        currency=original.currency,
        minor_units=original.minor_units,
        source_ref=command.source_ref,
        occurred_at=command.occurred_at,
        effects=(),
        projection_hint=ProjectionHint(
            pay_back=PayBackLine(
                PAID,
                Decimal(asked.amount),
                asked.request_ref,
                asked.settlement_id,
                command.cash_ref.strip(),
                asked.posting_group_id,
            )
        ),
    )


def returned(db: Session, scope: TenantScope, command: PayBackReturned) -> Any:
    """The bank sent it back: owed again, and not credit until cancelled."""
    from dotmac_billing import service

    row = _row(db, scope, command.paid_group_id, PAID)
    original = db.get(models.PostingGroup, command.paid_group_id)
    if row.billing_account_id != command.billing_account_id or original is None:
        raise BillingRuleViolation("not_found", "no such step of paying back")
    if reversed_already(db, scope, row.posting_group_id):
        raise BillingRuleViolation("pay_back_returned", "it is back already")
    return service._post_group(
        db,
        scope=scope,
        account_id=row.billing_account_id,
        kind="reversal",
        currency=original.currency,
        minor_units=original.minor_units,
        source_ref=command.source_ref,
        occurred_at=command.occurred_at,
        effects=(),
        reverses_group_id=original.id,
    )


def _undo_asked(
    db: Session, scope: TenantScope, row: Any, *, at: datetime, source_ref: str
) -> Any:
    from dotmac_billing import money_back, service
    from dotmac_billing.earmarks import claim_on

    change = ReversePostingGroupCommand(
        posting_group_id=row.posting_group_id,
        occurred_at=at,
        source_ref=source_ref,
    )
    # money once set aside for an order goes back to the order
    claim_id = claim_on(db, scope, row.settlement_id)
    if claim_id is None:
        return service.reverse_posting_group(db, scope=scope, command=change)
    return money_back.reverse_on_claim(
        db, scope, claim_id, change, actor_ref="pay_back"
    )


def cancel(db: Session, scope: TenantScope, command: CancelPayBack) -> Any:
    """Not paid and not going to be: the money is the account's credit again."""
    row = _row(db, scope, command.asked_group_id, ASKED)
    if row.billing_account_id != command.billing_account_id:
        raise BillingRuleViolation("not_found", "no such step of paying back")
    if standing_paid(db, scope, row.posting_group_id) is not None:
        raise BillingRuleViolation("pay_back_paid", "this was paid already")
    if excess_rows(
        db, scope, models.PayBackPosting.asked_group_id == row.posting_group_id
    ):
        # cancelling would make credit of money the provider has taken too
        raise BillingRuleViolation(
            "pay_back_taken_back",
            "a provider or bank took this money back as well; take that back first",
        )
    undone = _bounce_reversed(db, scope, row.posting_group_id)
    if undone is not None:
        return undone  # a bounce undid it already
    return _undo_asked(
        db, scope, row, at=command.occurred_at, source_ref=command.source_ref
    )


def stopping(
    db: Session, scope: Any, settlement_id: UUID
) -> list[tuple[str, Any, bool]]:
    """The requests that stop when this payment's unused money is not enough:
    (request, its "asked" steps, whether something taken still stands on one,
    which makes stopping it wrong: it would be credit beside the loss)."""
    if not isinstance(scope, TenantScope):
        return []
    kept = models.PayBackPosting
    hit = _asked_lines(db, scope, kept.settlement_id == settlement_id)
    found: list[tuple[str, Any, bool]] = []
    for request in sorted({row.request_ref for row in hit}):
        lines = _asked_lines(db, scope, kept.request_ref == request)
        if not _is_out(db, scope, request, lines):
            over = excess_rows(
                db,
                scope,
                kept.asked_group_id.in_([row.posting_group_id for row in lines]),
            )
            found.append((request, lines, bool(over)))
    return found


def withdraw_for_bounce(
    db: Session, scope: Any, *, settlement_id: UUID, at: datetime
) -> list[Any]:
    """Money of a payment left the provider or did not come in, and its unused
    money is not enough. A request not yet on its way stops as a whole. What is
    sent or with the bank is never undone: those "asked" steps of this payment
    are returned."""
    if not isinstance(scope, TenantScope):
        return []
    kept = models.PayBackPosting
    hit = _asked_lines(db, scope, kept.settlement_id == settlement_id)
    out: list[Any] = []
    # asked before anything is stopped: as Cancel is refused
    if any(over for *_, over in stopping(db, scope, settlement_id)):
        raise BillingRuleViolation(
            "pay_back_returned_taken_back",
            "A provider or bank took money of a pay-back that the bank has since "
            "sent back. Take that entry back first, or record the pay-back as "
            "sent again",
        )
    for request in sorted({row.request_ref for row in hit}):
        answers = [
            told(db, scope.tenant_id, request, settlement_id) for told in ON_WITHDRAWN
        ]
        lines = _asked_lines(db, scope, kept.request_ref == request)
        if any(answers) or _is_out(db, scope, request, lines):
            out += [row for row in lines if row.settlement_id == settlement_id]
            continue
        for row in lines:
            _undo_asked(
                db,
                scope,
                row,
                at=at,
                source_ref=f"{_BOUNCE}{settlement_id}:{row.posting_group_id}",
            )
    return out


__all__ = [
    "IS_OUT",
    "ON_RESTORED",
    "LOSS",
    "OWED",
    "ON_WITHDRAWN",
    "AskPayBack",
    "CancelPayBack",
    "PayBackReturned",
    "PayBackSent",
    "Payable",
    "PayablePayment",
    "account_facts",
    "asked_of",
    "excess_rows",
    "out_lines",
    "owed_of",
    "holder_name",
    "tell_holder",
    "account_of_settlement",
    "payable",
    "standing_paid",
]
