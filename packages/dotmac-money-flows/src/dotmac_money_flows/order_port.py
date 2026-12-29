"""An order that waits for its payment, as the module that owns orders says it.

Billing knows no order. The owner of orders binds these two answers; without
them a payment naming an order is not placed. Who tells whom: the owner says
what is still to pay (``owed``), this module books the money and then says what
it set aside (``paid``), both in one save.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from dotmac_billing import ON_TAKEN_BACK, payment_stands, released_as
from dotmac_durable_timers import enqueue_task
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.jobs import RunFailed
from dotmac_kernel.money import Money, currency
from pydantic import BaseModel
from sqlalchemy.orm import Session

from dotmac_money_flows._order_hold import SOURCE

ORDER_TARGET: Final = "order:"
TELL_ORDER_TASK: Final = "money_flows:tell_order"


@dataclass(frozen=True)
class OrderOwed:
    number: str
    billing_account_id: UUID
    #: What must still arrive before the order goes on; never the whole total
    #: when a part is in already.
    owing: Money
    #: False once it is paid, ended or cancelled: money then stays unused.
    waiting: bool
    #: Addresses already held for the customer, lower case. Never shown.
    payer_addresses: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LineShare:
    """One line's part of an order's money: its price, VAT in. ``kept``: a
    service line not billed yet, so its part is kept for it."""

    line_id: UUID
    price: Decimal
    kept: bool


class OrderFacts(Protocol):
    """``paid`` and ``taken_back`` are each said later, in a save of their own,
    and tried again: a fault there never undoes money that is booked, and one
    thing may be said twice."""

    def owed(self, db: Session, tenant_id: UUID, order_id: UUID) -> OrderOwed | None:
        """Locks the order until the save ends; None where there is none."""
        ...

    def order_of_line(self, db: Session, tenant_id: UUID, line_id: UUID) -> UUID | None:
        """The order a sold line belongs to; no lock."""
        ...

    def order_by_number(self, db: Session, tenant_id: UUID, number: str) -> UUID | None:
        """The order a person knows by this number."""
        ...

    def shares(
        self, db: Session, tenant_id: UUID, order_id: UUID
    ) -> tuple[LineShare, ...]:
        """Each line of the order still wanted, and its part of the money."""
        ...

    def draws_no_more(self, db: Session, tenant_id: UUID, order_id: UUID) -> bool:
        """The order is cancelled, or no line of it waits for its first bill; a
        line nobody answers for counts as waiting. Locks the order."""
        ...

    def paid(
        self,
        db: Session,
        tenant_id: UUID,
        order_id: UUID,
        settlement_id: UUID,
        set_aside: Money,
    ) -> None:
        """The money is booked and set aside for the order. It may be less than
        was owed: the order then waits on."""
        ...

    def taken_back(
        self,
        db: Session,
        tenant_id: UUID,
        order_id: UUID,
        settlement_id: UUID,
        amount: Money,
        booking_id: UUID | None = None,
    ) -> None:
        """Money set aside for the order did not stay: bounced, or given back by
        somebody else than the order's owner. What hasn't started should wait
        and a person be told; what runs is not cut off by this."""
        ...


_FACTS: list[OrderFacts] = []


def bind_order_facts(facts: OrderFacts | None) -> None:
    _FACTS[:] = [] if facts is None else [facts]


def order_owed(db: Session, tenant_id: UUID, order_id: UUID) -> OrderOwed | None:
    return _FACTS[0].owed(db, tenant_id, order_id) if _FACTS else None


def order_of_line(db: Session, tenant_id: UUID, line_id: UUID) -> UUID | None:
    return _FACTS[0].order_of_line(db, tenant_id, line_id) if _FACTS else None


def order_by_number(db: Session, tenant_id: UUID, number: str) -> UUID | None:
    return _FACTS[0].order_by_number(db, tenant_id, number) if _FACTS else None


def shares_of(db: Session, tenant_id: UUID, order_id: UUID) -> tuple[LineShare, ...]:
    return _FACTS[0].shares(db, tenant_id, order_id) if _FACTS else ()


def draws_no_more(db: Session, tenant_id: UUID, order_id: UUID) -> bool:
    return bool(_FACTS) and _FACTS[0].draws_no_more(db, tenant_id, order_id)


class TellOrderArgs(BaseModel):
    what: Literal["paid", "taken_back"]
    order_id: UUID
    settlement_id: UUID
    amount: str
    currency_code: str
    confirmation_id: UUID | None = None
    intent_reference: str | None = None
    #: Of a taking back: its booking, and what was set aside to begin with.
    booking_id: UUID | None = None
    set_aside: str | None = None


#: Told when a telling gave up: (db, tenant, what was to be said).
UNTOLD: Final[list[Callable[[Session, UUID, TellOrderArgs], None]]] = []


def queue_telling(db: Session, tenant_id: UUID, args: TellOrderArgs) -> None:
    """In the save that books the money; said after it, in a save of its own."""
    enqueue_task(
        db,
        tenant_id=tenant_id,
        task=TELL_ORDER_TASK,
        args=args,
        dedupe_key=(
            f"money_flows.tell_order:{args.what}:{args.order_id}:"
            f"{args.settlement_id}:{args.booking_id or args.amount}"
        ),
    )


def tell_order(db: Session, args: TellOrderArgs, context: Any) -> None:
    if not _FACTS:
        raise LookupError("nobody owns orders here")
    tenant_id = context.tenant_id
    money = Money.of(args.amount, currency(args.currency_code))
    # a payment that bounced altogether before its telling is not said at all
    stands = payment_stands(db, tenant_id, args.settlement_id)
    told = (tenant_id, args.order_id, args.settlement_id)
    if args.what == "paid":
        if stands:
            _FACTS[0].paid(db, *told, money)
        return
    # A part taken back before the payment was told would be lost on an owner
    # that knows no such money yet: say the payment first. The owner keeps it
    # once, so whichever telling runs first, what stays is right.
    if stands and args.set_aside is not None:
        _FACTS[0].paid(db, *told, Money.of(args.set_aside, money.currency))
    _FACTS[0].taken_back(db, *told, money, booking_id=args.booking_id)


def tell_order_failed(db: Session, args: RunFailed, context: Any) -> None:
    """Out of attempts: listed for finance."""
    given = TellOrderArgs.model_validate(args.args)
    for tell in UNTOLD:
        tell(db, context.tenant_id, given)


def _taken_back(
    db: Session,
    tenant_id: UUID,
    settlement_id: UUID,
    left_it: tuple[tuple[str, str, str, Money, Money], ...],
    booking_id: UUID,
) -> None:
    if not _FACTS:
        return
    for system, kind, ident, amount, set_aside in left_it:
        if (system, kind) == (SOURCE, "order"):
            # the order never had what was freed as more than it lacked
            over = released_as(
                db,
                TenantScope(tenant_id),
                settlement_id,
                f"order:{ident}:excess:",
            )
            set_aside = Money.of(set_aside.amount - over, set_aside.currency)
            queue_telling(
                db,
                tenant_id,
                TellOrderArgs(
                    what="taken_back",
                    order_id=UUID(ident),
                    settlement_id=settlement_id,
                    amount=str(amount.amount),
                    currency_code=amount.currency.code,
                    booking_id=booking_id,
                    set_aside=str(set_aside.amount),
                ),
            )


if _taken_back not in ON_TAKEN_BACK:  # others listen on it too
    ON_TAKEN_BACK.append(_taken_back)


__all__ = [
    "ORDER_TARGET",
    "LineShare",
    "OrderFacts",
    "OrderOwed",
    "bind_order_facts",
    "order_owed",
    "queue_telling",
]
