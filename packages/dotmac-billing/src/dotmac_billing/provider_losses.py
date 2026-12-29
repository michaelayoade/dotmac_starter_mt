"""Our own loss at a payment provider: it took more than the payment held.

A refund and a lost dispute can both really be taken of one payment. What is
above the payment is never the customer's debt and carries no VAT: it is a cost
(Dr provider losses, Cr the provider's account). Company currency only, dated
the day of the press, never a past day. One entry for one return, and the same
press asked again gives the same answer. The entry is billing's, so that an
application without books sends it in its daily total.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import Entry, KeptOrder, Line
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.command_guard import told
from dotmac_kernel.commands import Locked
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.models import BookingOrderSent
from dotmac_posting_contracts import CASH, PROVIDER_LOSS, SOURCE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import models, service
from dotmac_billing.errors import BillingRuleViolation

KIND: Final = "provider_loss"
#: A return's commands write its loss by this name (`command_guard.told`), not
#: by declaring the table: the two loss commands write it under no account, and
#: one table has one root.
_WRITER: Final = "billing's commands"


@dataclass(frozen=True, slots=True)
class BookProviderLoss:
    """``return_id``: the return of the payment provider this is the loss of;
    ``reference``: the payment's, or the dispute's where no payment is known."""

    return_id: UUID
    provider_type: str
    reference: str
    currency: str
    amount: Decimal
    actor_ref: str


@dataclass(frozen=True, slots=True)
class TakeBackProviderLoss:
    record_id: UUID
    day: date
    reason: str


def standing(db: Session, tenant_id: UUID, return_id: UUID) -> UUID | None:
    """The loss that stands for this return."""
    row = models.ProviderLoss
    return db.scalar(
        select(row.id).where(
            row.tenant_id == tenant_id,
            row.return_id == return_id,
            row.status == "booked",
        )
    )


def _own_currency(db: Session, tenant_id: UUID, currency: str) -> None:
    """One rule for both ways a loss is booked."""
    if currency != company_currency(db, tenant_id):
        raise BillingRuleViolation(
            "provider_loss_foreign",
            "A loss in another currency is not booked here: give it to your "
            "accountant.",
        )


def _refuse_second(db: Session, tenant_id: UUID, return_id: UUID) -> None:
    """One movement, one loss: the database holds the same."""
    if standing(db, tenant_id, return_id) is not None:
        raise BillingRuleViolation(
            "provider_loss_already", "a loss is booked for this already"
        )


def with_return(
    db: Session,
    tenant_id: UUID,
    *,
    posting_group_id: UUID,
    movement_id: UUID | None,
    provider_type: str,
    reference: str,
    currency: str,
    amount: Decimal,
    occurred_at: datetime,
    actor_ref: str,
) -> None:
    """The record of a loss that a return's own entry books. ``movement_id``:
    the payment provider's return it is, where the caller knows one; else the
    entry stands for it."""
    _own_currency(db, tenant_id, currency)
    return_id = movement_id or posting_group_id
    _refuse_second(db, tenant_id, return_id)
    with told(db, "billing", _WRITER):
        db.add(
            models.ProviderLoss(
                id=uuid4(),
                tenant_id=tenant_id,
                return_id=return_id,
                posting_group_id=posting_group_id,
                provider_type=provider_type[:40],
                reference=reference[:160],
                currency=currency,
                day=company_day(db, tenant_id, occurred_at),
                amount=amount,
                lines=[],
                booked_by=actor_ref[:255],
            )
        )
        db.flush()


def movement_of(db: Session, tenant_id: UUID, posting_group_id: UUID) -> UUID | None:
    """The provider's return that entry's loss was booked for, where one was
    said."""
    row = models.ProviderLoss
    found = db.scalar(
        select(row.return_id).where(
            row.tenant_id == tenant_id,
            row.posting_group_id == posting_group_id,
            row.status == "booked",
        )
    )
    return None if found == posting_group_id else found


def end_with_return(
    db: Session, tenant_id: UUID, posting_group_id: UUID, occurred_at: datetime
) -> None:
    """The return's entry was reversed: its loss no longer stands."""
    row = models.ProviderLoss
    # imported here: the manifest stands on this file
    from dotmac_billing.manifest import module

    with told(db, "billing", _WRITER):
        for found in db.scalars(
            select(models.ProviderLoss)
            .where(
                row.tenant_id == tenant_id,
                row.posting_group_id == posting_group_id,
                row.status == "booked",
            )
            .with_for_update()
        ):
            with acting(db, module, models.ProviderLoss, "take_back"):
                found.status = "unbooked"
                found.unbooked_on = company_day(db, tenant_id, occurred_at)
        db.flush()


def book(
    db: Session, scope: TenantScope, value: BookProviderLoss, now: datetime
) -> models.ProviderLoss:
    """One entry for one return: asked again it answers with that entry, and
    with another content it is refused."""
    tenant_id = scope.tenant_id

    def operation(session: Session) -> dict[str, object]:
        _own_currency(session, tenant_id, value.currency)
        _refuse_second(session, tenant_id, value.return_id)
        if value.amount <= 0:
            raise BillingRuleViolation("provider_loss_nothing", "there is no loss")
        provider = [[SOURCE, f"payments:{value.provider_type}"]]
        # [account, role, debit, credit, keys], as a payout keeps its lines
        lines: list[Any] = [
            ["", PROVIDER_LOSS, str(value.amount), "0", provider],
            ["", CASH, "0", str(value.amount), provider],
        ]
        made = models.ProviderLoss(
            id=uuid4(),
            tenant_id=tenant_id,
            return_id=value.return_id,
            provider_type=value.provider_type,
            reference=value.reference,
            currency=value.currency,
            day=company_day(session, tenant_id, now),
            amount=value.amount,
            lines=lines,
            booked_by=value.actor_ref[:255],
        )
        session.add(made)
        session.flush()
        return {"loss_id": str(made.id)}

    outcome = service._idempotent(
        db,
        scope=scope,
        operation_scope="billing.provider_loss.book",
        key=str(value.return_id),
        fingerprint=fingerprint_of(
            {
                "provider": value.provider_type,
                "currency": value.currency,
                "amount": value.amount,
            }
        ),
        operation=operation,
    )
    row = db.get_one(models.ProviderLoss, UUID(str(outcome.result["loss_id"])))
    if row.status != "booked":  # the old answer must not book it again
        raise BillingRuleViolation(
            "provider_loss_taken_back", "this loss was taken back"
        )
    return row


def take_back(
    db: Session, scope: TenantScope, value: TakeBackProviderLoss, now: datetime
) -> models.ProviderLoss:
    row = db.get(models.ProviderLoss, value.record_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise BillingRuleViolation("not_found", "there is no such loss")
    if row.posting_group_id is not None:
        raise BillingRuleViolation(
            "provider_loss_of_a_return",
            "this loss was booked with a return: reverse that entry instead",
        )
    if not row.day <= value.day <= company_day(db, scope.tenant_id, now):
        raise BillingRuleViolation(
            "provider_loss_day", "a day from the loss's own up to today"
        )
    # imported here: the manifest stands on this file
    from dotmac_billing.manifest import module

    with acting(db, module, models.ProviderLoss, "take_back"):
        row.status = "unbooked"
        row.unbooked_on = value.day
    db.flush()
    return row


def entry_of(row: models.ProviderLoss) -> Entry:
    return Entry(
        day=row.day,
        currency=row.currency,
        lines=tuple(
            Line(
                **({"account_id": UUID(account)} if account else {"role": role}),
                debit=Decimal(debit),
                credit=Decimal(credit),
                keys=tuple((name, said) for name, said in keys),
            )
            for account, role, debit, credit, keys in row.lines
        ),
        may_post_later=True,
    )


def book_entry(locked: Locked, value: Any, record: Any) -> Entry:
    return entry_of(record)


def _said(row: models.ProviderLoss) -> Mapping[str, Any]:
    def number(text: str) -> str:
        return format(Decimal(text).normalize(), "f")

    return {
        "day": row.day.isoformat(),
        "currency": row.currency,
        "rate": None,
        "lines": sorted(
            [f"role:{role}", number(debit), number(credit), [], sorted(keys)]
            for _, role, debit, credit, keys in row.lines
        ),
    }


def kept(db: Session, tenant_id: UUID, sent: Any) -> Sequence[KeptOrder]:
    """Losses of an application without books that no total holds yet, and the
    taking back of those a total does hold."""
    row = models.ProviderLoss
    mark = BookingOrderSent

    def marked(part: str) -> set[UUID]:
        return set(
            db.scalars(
                select(mark.order_id).where(
                    mark.tenant_id == tenant_id,
                    mark.owner == "billing",
                    mark.part == part,
                )
            )
        )

    in_books, gone = marked("here"), marked("book")
    found = []
    for made in db.scalars(
        select(row).where(row.tenant_id == tenant_id).order_by(row.id)
    ):
        if made.posting_group_id is not None:
            continue  # the return's own entry carries it
        order = ("billing", made.id, KIND, made.id)
        if made.status == "booked":
            if made.id not in gone and made.id not in in_books:
                found.append(KeptOrder(*order, _said(made), may_post_later=True))
        elif made.id in gone and made.id not in marked("end"):
            # what these books held is reversed there, never in a total
            found.append(
                KeptOrder(
                    *order,
                    _said(made),
                    "end",
                    made.unbooked_on,
                    here=made.id in in_books,
                )
            )
    return found


__all__ = [
    "BookProviderLoss",
    "TakeBackProviderLoss",
    "book",
    "book_entry",
    "end_with_return",
    "movement_of",
    "with_return",
    "entry_of",
    "kept",
    "standing",
    "take_back",
]
