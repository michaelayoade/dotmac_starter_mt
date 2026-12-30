"""A provider's payout in the books (D-607): the bank gets what it was paid,
the fee is a cost and the provider's account falls.

Only what the provider was holding is taken off its account: every payment of
the payout must be one billing booked to that provider. A gap nobody explains
waits, and never becomes a cost. The entry is billing's, so that an application
without books sends it in its daily total.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import Entry, KeptOrder, Line, bound_ledger, has_books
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

    stored: Any = row.lines
    return {
        "day": row.paid_on.isoformat(),
        "currency": row.currency,
        "rate": None,
        "lines": sorted(
            [
                line[0] or f"role:{line[1]}",
                number(line[2]),
                number(line[3]),
                [],
                sorted(line[4]),
            ]
            for line in stored
        ),
    }


class _Marks:
    """What the marks of billing's own orders say, and its history of the taking
    backs of one kind (``action``)."""

    def __init__(self, db: Session, tenant_id: UUID, action: str) -> None:
        self.db, self.tenant_id = db, tenant_id
        mark = BookingOrderSent
        self.parts: dict[UUID, set[str]] = {}
        for order_id, part in db.execute(
            select(mark.order_id, mark.part).where(
                mark.tenant_id == tenant_id, mark.owner == "billing"
            )
        ):
            self.parts.setdefault(order_id, set()).add(part)
        event = AuditEvent
        #: record -> (when it was taken back, whether an entry was reversed here)
        self.back: dict[str, tuple[datetime | None, bool]] = {
            str(record): (at, details.get("booking") not in (None, "not booked"))
            for record, at, details in db.execute(
                select(event.entity_id, event.created_at, event.details)
                .where(event.tenant_id == tenant_id, event.action == action)
                .order_by(event.created_at)
            )
        }

    def of(self, record_id: UUID) -> set[str]:
        return self.parts.get(record_id, set())

    def taken_back_at(self, record_id: UUID) -> datetime | None:
        return self.back.get(str(record_id), (None, False))[0]

    def still_in_the_books(self, record_id: UUID, kind: str) -> bool:
        """Whether an entry these books made still has to be reversed: it was
        taken back while they were away."""
        if self.back.get(str(record_id), (None, False))[1]:
            return False
        if "open" in self.of(record_id) or not has_books():
            return True
        booked = bound_ledger().booked(
            self.db,
            tenant_id=self.tenant_id,
            owner="billing",
            kind=kind,
            document_id=record_id,
        )
        return booked is not None


def orders_of(
    db: Session,
    tenant_id: UUID,
    kind: str,
    action: str,
    made: Iterable[tuple[UUID, dict[str, Any], datetime, date | None]],
) -> tuple[list[KeptOrder], list[KeptOrder]]:
    """For payouts and losses at a provider, whose records are their own orders:
    ``made`` is (id, entry, when it was made, the day it was taken back or None).
    What `kept_not_sent` gives, and what `ended_before_sent` does: taken back
    before it was in any total or book. ``action``: the command that takes back."""
    marks = _Marks(db, tenant_id, action)
    waiting, ended = [], []
    for record_id, said, entered, ended_on in made:
        parts = marks.of(record_id)
        order = KeptOrder(
            "billing",
            record_id,
            kind,
            record_id,
            said,
            ended_on=ended_on,
            may_post_later=True,
            entered_at=entered,
            ended_at=marks.taken_back_at(record_id),
        )
        if ended_on is None:
            if not parts & {"book", "here"}:
                waiting.append(order)
        elif "end" in parts:
            continue
        elif "here" in parts:
            # what these books held is reversed there, never in a total
            if marks.still_in_the_books(record_id, kind):
                waiting.append(replace(order, part="end", here=True))
        elif "book" in parts:
            waiting.append(replace(order, part="end"))
        else:
            ended.append(order)
    return waiting, ended


def _orders(db: Session, tenant_id: UUID) -> tuple[list[KeptOrder], list[KeptOrder]]:
    row = models.PayoutBooking
    return orders_of(
        db,
        tenant_id,
        KIND,
        "billing.payout.unbook",
        (
            (made.id, dict(_said(made)), made.created_at, made.unbooked_on)
            for made in db.scalars(
                select(row).where(row.tenant_id == tenant_id).order_by(row.id)
            )
        ),
    )


def kept(db: Session, tenant_id: UUID, sent: Any) -> Sequence[KeptOrder]:
    """Payout bookings of an application without books that no total holds yet,
    and the taking back of those a total or these books do hold."""
    return _orders(db, tenant_id)[0]


def ended(db: Session, tenant_id: UUID) -> Sequence[KeptOrder]:
    """Those taken back before they were in any total or book."""
    return _orders(db, tenant_id)[1]


__all__ = [
    "BookPayout",
    "UnbookPayout",
    "book",
    "book_entry",
    "ended",
    "entry_of",
    "kept",
    "orders_of",
    "standing",
    "unbook",
]
