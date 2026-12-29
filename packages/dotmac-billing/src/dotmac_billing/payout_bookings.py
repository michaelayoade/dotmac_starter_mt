"""A provider's payout in the books (D-607): the bank gets what it was paid,
the fee is a cost and the provider's account falls.

Only what the provider was holding is taken off its account: every payment of
the payout must be one billing booked to that provider. A gap nobody explains
waits, and never becomes a cost. The entry is billing's, so that an application
without books sends it in its daily total.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import Entry, KeptOrder, Line, has_books
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Locked
from dotmac_kernel.display import company_currency
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_posting_contracts import CASH, DESTINATION, PROVIDER_FEE, SOURCE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.errors import BillingRuleViolation

KIND: Final = "payout"


@dataclass(frozen=True, slots=True)
class BookPayout:
    """``lines``: each payment in it and what the customer paid. ``bank_ref``
    names the bank; ``bank_account_id`` is its own account in these books, where
    one is known. ``taken_off``: money given back that the provider netted.
    ``brought_back``: what it paid back for refunds that failed; a payout may
    be only that, with no line."""

    payout_id: UUID
    provider_type: str
    reference: str
    currency: str
    paid_on: date
    net: Decimal
    lines: tuple[tuple[str, Decimal], ...]
    taken_off: Decimal
    bank_ref: str
    actor_ref: str
    bank_account_id: UUID | None = None
    brought_back: Decimal = Decimal(0)
    #: Left out of an old key's fingerprint while it is nothing.
    at_default_left_out: ClassVar[tuple[str, ...]] = ("brought_back",)


@dataclass(frozen=True, slots=True)
class UnbookPayout:
    record_id: UUID
    day: date
    reason: str


def _source(provider: str) -> str:
    return f"payments:{provider}"


def _held_by_provider(db: Session, tenant_id: UUID, value: BookPayout) -> None:
    """Each payment was booked to this provider's account, at this amount."""
    receipt = models.ConfirmedSettlement
    named = models.SettlementCashDestination
    found = {
        row.source_settlement_key: row
        for row in db.scalars(
            select(receipt).where(
                receipt.tenant_id == tenant_id,
                receipt.source_system == _source(value.provider_type),
                receipt.source_settlement_key.in_([ref for ref, _ in value.lines]),
            )
        )
    }
    elsewhere = set(
        db.scalars(
            select(named.settlement_id).where(
                named.tenant_id == tenant_id,
                named.settlement_id.in_([row.id for row in found.values()]),
            )
        )
    )
    for reference, gross in value.lines:
        row = found.get(reference)
        if (
            row is None
            or row.id in elsewhere
            or row.currency != value.currency
            or Decimal(row.amount) != gross
        ):
            raise BillingRuleViolation(
                "payout_line_not_held",
                f"payment {reference} is not recorded as held by the provider",
            )


def _figures(db: Session, tenant_id: UUID, value: BookPayout) -> tuple[Decimal, ...]:
    """(gross, fee), or why the payout waits."""
    if value.currency != company_currency(db, tenant_id):
        raise BillingRuleViolation(
            "payout_foreign", "a payout in another currency is not booked yet"
        )
    _held_by_provider(db, tenant_id, value)
    gross = sum((amount for _, amount in value.lines), Decimal(0))
    fee = gross - value.taken_off + value.brought_back - value.net
    if value.taken_off < 0 or value.brought_back < 0 or fee < 0:
        raise BillingRuleViolation(
            "payout_does_not_add_up",
            "more was paid out than the payments less what was taken off",
        )
    if fee and not value.lines:
        raise BillingRuleViolation(
            "payout_does_not_add_up",
            "no payment is in it, so the provider can have kept nothing",
        )
    most = resolve_value(
        db,
        SettingDomain("payments"),
        "payout_most_kept_percent",
        tenant_id=tenant_id,
    )
    if fee * 100 > gross * Decimal(str(most)):
        raise BillingRuleViolation(
            "payout_keeps_too_much",
            "the provider kept more than expected: say what was taken off",
        )
    return gross, fee


def book(db: Session, scope: TenantScope, value: BookPayout) -> models.PayoutBooking:
    tenant_id = scope.tenant_id
    gross, fee = _figures(db, tenant_id, value)
    row = models.PayoutBooking
    if db.scalar(
        select(row.id).where(
            row.tenant_id == tenant_id,
            row.payout_id == value.payout_id,
            row.status == "booked",
        )
    ):
        raise BillingRuleViolation("payout_booked", "this payout is already booked")
    provider = [[SOURCE, _source(value.provider_type)]]
    # [account or "", role or "", debit, credit, keys]
    bank = (
        [str(value.bank_account_id), ""]
        if value.bank_account_id is not None and has_books()
        else ["", CASH]
    )
    keys = [] if bank[0] else [[DESTINATION, value.bank_ref]]
    lines: list[Any] = [[*bank, str(value.net), "0", keys]]
    if fee:
        lines.append(["", PROVIDER_FEE, str(fee), "0", provider])
    # the provider holds less by what it paid out of the payments, and by what it
    # gave back of refunds that failed
    held_less = gross - value.taken_off + value.brought_back
    lines.append(["", CASH, "0", str(held_less), provider])
    made = row(
        id=uuid4(),
        tenant_id=tenant_id,
        payout_id=value.payout_id,
        provider_type=value.provider_type,
        reference=value.reference,
        currency=value.currency,
        paid_on=value.paid_on,
        gross=gross,
        net=value.net,
        fee=fee,
        taken_off=value.taken_off,
        brought_back=value.brought_back,
        lines=lines,
        booked_by=value.actor_ref[:255],
    )
    db.add(made)
    db.flush()
    return made


def unbook(
    db: Session, scope: TenantScope, value: UnbookPayout
) -> models.PayoutBooking:
    row = db.get(models.PayoutBooking, value.record_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise BillingRuleViolation("not_found", "there is no such payout booking")
    # imported here: the manifest stands on this file
    from dotmac_billing.manifest import module

    with acting(db, module, models.PayoutBooking, "unbook"):
        row.status, row.unbooked_on = "unbooked", value.day
    db.flush()
    return row


def standing(db: Session, tenant_id: UUID, payout_id: UUID) -> UUID | None:
    """The booking that stands for this payout."""
    row = models.PayoutBooking
    return db.scalar(
        select(row.id).where(
            row.tenant_id == tenant_id,
            row.payout_id == payout_id,
            row.status == "booked",
        )
    )


def entry_of(row: models.PayoutBooking) -> Entry:
    """Dated the day the bank was paid; a closed month takes it on the first
    open day, as a sale."""
    return Entry(
        day=row.paid_on,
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


def _said(row: models.PayoutBooking) -> Mapping[str, Any]:
    def number(text: str) -> str:
        return format(Decimal(text).normalize(), "f")

    return {
        "day": row.paid_on.isoformat(),
        "currency": row.currency,
        "rate": None,
        "lines": sorted(
            [f"role:{role}", number(debit), number(credit), [], sorted(keys)]
            for _, role, debit, credit, keys in row.lines
        ),
    }


def kept(db: Session, tenant_id: UUID, sent: Any) -> Sequence[KeptOrder]:
    """Payout bookings of an application without books that no total holds yet,
    and the taking back of those a total does hold."""
    row = models.PayoutBooking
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
    "BookPayout",
    "UnbookPayout",
    "book",
    "book_entry",
    "entry_of",
    "kept",
    "standing",
    "unbook",
]
