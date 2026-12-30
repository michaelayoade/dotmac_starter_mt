"""What purchasing asks of other modules. The application binds each; neither
side imports the other."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from dotmac_kernel.commands import Answer, Call, Command, Ground, Key
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import (
    Refused,
)

_LOG = logging.getLogger(__name__)


def _one_giver(question: str, bound: object, given: object) -> None:
    """Two givers for one question refuse the start: which of them counted would
    hang on the order the modules are listed in. None takes a giver away."""
    if bound is not None and given is not None and bound is not given:
        raise RuntimeError(
            f"dotmac-procurement: two answer {question}: {_named(bound)} and "
            f"{_named(given)}. Connect one."
        )


def _named(giver: object) -> str:
    kind = giver if hasattr(giver, "__qualname__") else type(giver)
    return f"{kind.__module__}.{getattr(kind, '__qualname__', '')}"


@dataclass(frozen=True)
class StockLine:
    item_id: UUID
    quantity: Decimal
    unit_cost: Decimal
    currency: str
    lot_code: str | None
    serial_numbers: str | None
    cause_line: UUID
    #: The "received, not yet billed" account of the delivery; None: today's.
    intake_account: UUID | None = None


class Approval(Protocol):
    """Who approves: the application's. ``subject`` is ``requisition``,
    ``purchase_order``, ``change_order``, ``award`` or
    ``award_above_estimate``; ``content`` is exactly what was submitted; ``key``
    tells one submission from the next; ``note`` is shown with what is asked."""

    def ask(
        self,
        ctx: Any,
        subject: str,
        record_id: UUID,
        content: str,
        key: str,
        note: str = "",
    ) -> str: ...

    def approved(
        self,
        ctx: Any,
        subject: str,
        record_id: UUID,
        run: str | None,
        content: str,
        key: str,
    ) -> bool: ...


class WithRecord(Protocol):
    """One press of a record that moves stock, in one save."""

    def __call__(
        self,
        ctx: ListContext,
        own: Call,
        stock: Callable[[], tuple[Command, Act]],
        *,
        key: Key,
        proof: Callable[[frozenset[str]], AbstractContextManager[Ground]],
        between: Sequence[Call] = (),
        after: Callable[[Ground], None] | None = None,
    ) -> Answer: ...


class StockIntake(Protocol):
    """Stock is optional; the inventory module's ``STOCK_INTAKE`` answers this."""

    def prepare(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        number: str,
        warehouse_id: UUID,
        day: date,
        cause_kind: str,
        cause_id: UUID,
        lines: Sequence[StockLine],
        out: bool = False,
    ) -> tuple[Command, Act]: ...

    def prepare_reversal(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        cause_kind: str,
        cause_id: UUID,
        day: date,
        reason: str,
    ) -> tuple[Command, Act] | None: ...

    def after_reversal(
        self,
        ctx: ListContext,
        document_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date,
        ground: Ground,
    ) -> None: ...

    @property
    def with_record(self) -> WithRecord: ...

    def undoing(
        self, cause_kind: str, cause_id: UUID
    ) -> AbstractContextManager[None]: ...

    def unit_of(self, db: Session, tenant_id: UUID, item_id: UUID) -> str | None: ...

    def category_chain(
        self, db: Session, tenant_id: UUID, item_id: UUID
    ) -> tuple[UUID, ...]: ...

    def serial_number(
        self,
        db: Session,
        tenant_id: UUID,
        serial_id: UUID,
        *,
        item_id: UUID,
        warehouse_id: UUID,
    ) -> str | None: ...


@dataclass(frozen=True)
class Billed:
    """What supplier bills hold against an order."""

    #: order line -> (quantity billed, amount billed without tax)
    lines: dict[UUID, tuple[Decimal, Decimal]]
    #: The order's total may not go below this (bills, advances paid).
    least_total: Decimal = Decimal(0)


#: (db, tenant_id, order id) -> what stands on the order and holds its cancel,
#: each as named to a person ("bill BILL-12"); numbers, never amounts. Only
#: cancel asks: ``billed`` is read for every open order at once.
Holders = Callable[[Session, UUID, UUID], Sequence[str]]
_holders: Holders | None = None


def bind_holders(holders: Holders | None) -> None:
    global _holders
    _holders = holders


def default_holders(holders: Holders) -> None:
    if _holders is None:
        bind_holders(holders)


def holders_known() -> bool:
    return _holders is not None


def holders(db: Session, tenant_id: UUID, order_id: UUID) -> Sequence[str]:
    return () if _holders is None else _holders(db, tenant_id, order_id)


@dataclass(frozen=True)
class ShortLine:
    item_id: UUID
    name: str
    quantity: Decimal
    unit: str


#: (db, tenant_id, material request id) -> who asked, and what the store is
#: short of. Raises when nothing may be asked for it.
Shortage = Callable[[Session, UUID, UUID], tuple[UUID | None, Sequence[ShortLine]]]

_shortage: Shortage | None = None

#: (db, tenant_id, order line id, piece number) -> the billed price, if billed.
PieceCost = Callable[[Session, UUID, UUID, int], Decimal | None]
#: (db, tenant_id, asset category id, currency) -> (the category's asset account,
#: "received, not billed"); None where a delivery is not booked.
AssetAccounts = Callable[[Session, UUID, UUID, str, bool], tuple[UUID, UUID] | None]
_piece_cost: PieceCost | None = None
_asset_accounts: AssetAccounts | None = None


def bind_piece_cost(piece_cost: PieceCost | None) -> None:
    global _piece_cost
    _piece_cost = piece_cost


def billed_piece(
    db: Session, tenant_id: UUID, order_line: UUID, number: int
) -> Decimal | None:
    if _piece_cost is None:
        return None
    return _piece_cost(db, tenant_id, order_line, number)


#: (db, tenant_id, order line id, received before, quantity, order price) ->
#: (how many, price) where bills came first, else None.
BilledParts = Callable[
    [Session, UUID, UUID, Decimal, Decimal, Decimal],
    Sequence[tuple[Decimal, Decimal]] | None,
]
_billed_parts: BilledParts | None = None


def bind_billed_parts(parts: BilledParts | None) -> None:
    global _billed_parts
    _billed_parts = parts


def billed_parts(
    db: Session,
    tenant_id: UUID,
    order_line: UUID,
    before: Decimal,
    quantity: Decimal,
    order_price: Decimal,
) -> Sequence[tuple[Decimal, Decimal]] | None:
    if _billed_parts is None:
        return None
    return _billed_parts(db, tenant_id, order_line, before, quantity, order_price)


#: (db, tenant_id, order line id, how many, order price) -> what the supplier's
#: credit will take off for them.
ReturnedWorth = Callable[[Session, UUID, UUID, Decimal, Decimal], Decimal]
_returned_worth: ReturnedWorth | None = None
#: (db, tenant_id) -> the price difference account.
_difference: Callable[[Session, UUID], UUID | None] | None = None


def bind_returned_worth(
    worth: ReturnedWorth | None,
    difference: Callable[[Session, UUID], UUID | None] | None,
) -> None:
    global _returned_worth, _difference
    _returned_worth, _difference = worth, difference


def returned_worth(
    db: Session, tenant_id: UUID, order_line: UUID, quantity: Decimal, price: Decimal
) -> Decimal:
    if _returned_worth is None:
        return quantity * price
    return _returned_worth(db, tenant_id, order_line, quantity, price)


def difference_account(db: Session, tenant_id: UUID) -> UUID | None:
    return None if _difference is None else _difference(db, tenant_id)


#: (db, tenant_id, order line id, return number, how many come back, received
#: now, order price) -> whether bills hold some of them at another price.
HeldDearer = Callable[[Session, UUID, UUID, str, Decimal, Decimal, Decimal], bool]
_held_dearer: HeldDearer | None = None


def bind_held_dearer(dearer: HeldDearer | None) -> None:
    global _held_dearer
    _held_dearer = dearer


def held_dearer(
    db: Session,
    tenant_id: UUID,
    order_line: UUID,
    return_number: str,
    coming: Decimal,
    received: Decimal,
    price: Decimal,
) -> bool:
    if _held_dearer is None:
        return False
    return _held_dearer(
        db, tenant_id, order_line, return_number, coming, received, price
    )


#: (ctx, return id, day, delivery's rate, [(order line, how many, order price)])
#: -> books what the bills' rates differ from the delivery's on these pieces as
#: exchange difference; and the reversal of that, (ctx, return id, day, reason).
ReturnRate = Callable[
    [Any, UUID, date, Decimal, list[tuple[UUID, Decimal, Decimal]]], None
]
ReturnRateUndo = Callable[[Any, UUID, date, str], None]
_return_rate: tuple[ReturnRate, ReturnRateUndo] | None = None


def bind_return_rate(book: ReturnRate | None, undo: ReturnRateUndo | None) -> None:
    global _return_rate
    _return_rate = None if book is None or undo is None else (book, undo)


def return_rate() -> tuple[ReturnRate, ReturnRateUndo] | None:
    return _return_rate


#: (db, tenant_id, order line, received before, quantity) -> the "received, not
#: yet billed" account this delivery is booked on; None: not booked.
IntakeAccount = Callable[[Session, UUID, UUID, Decimal, Decimal], UUID | None]
_intake_account: IntakeAccount | None = None


def bind_intake_account(account: IntakeAccount | None) -> None:
    """By whoever knows which bills came before a delivery."""
    global _intake_account
    _intake_account = account


#: The same, by stock itself: asked only where nobody knows the bills.
_stock_account: IntakeAccount | None = None


def bind_stock_account(account: IntakeAccount | None) -> None:
    global _stock_account
    _one_giver("which account stock is received on", _stock_account, account)
    _stock_account = account


def intake_account(
    db: Session, tenant_id: UUID, order_line: UUID, before: Decimal, quantity: Decimal
) -> UUID | None:
    asked = _intake_account or _stock_account
    if asked is None:
        return None
    return asked(db, tenant_id, order_line, before, quantity)


def bind_asset_accounts(accounts: AssetAccounts | None) -> None:
    global _asset_accounts
    _asset_accounts = accounts


def asset_accounts(
    db: Session,
    tenant_id: UUID,
    category_id: UUID,
    currency: str,
    expensed: bool = False,
) -> tuple[UUID, UUID] | None:
    """``(account of the asset, received not billed)``. ``expensed``: for a
    piece the register keeps no cost of, whose first account is its expense."""
    if _asset_accounts is None:
        return None
    return _asset_accounts(db, tenant_id, category_id, currency, expensed)


_stock: StockIntake | None = None
_bills: Callable[[Session, UUID, UUID], Sequence[str]] | None = None
_billed: Callable[[Session, UUID, UUID], Billed] | None = None
_credit: Callable[[Any, str, Sequence[tuple[UUID, Decimal]]], None] | None = None
_uncredit: Callable[[Any, str, str], Sequence[tuple[Any, Any]]] | None = None
_approval: Approval | None = None


def stock_item(line: Any) -> UUID | None:
    """The stock item a line names: the one picked, or an id written as text."""
    if line.item_id is not None:
        return line.item_id
    try:
        return UUID(line.item_ref or "")
    except ValueError:
        return None


def bind_stock(intake: StockIntake | None) -> None:
    global _stock
    _one_giver("what takes stock in", _stock, intake)
    _stock = intake


def bind_shortage(shortage: Shortage | None) -> None:
    global _shortage
    _one_giver("what the store is short of", _shortage, shortage)
    _shortage = shortage


def shortage() -> Shortage:
    if _shortage is None:
        raise Refused("stock is not installed: nothing says what is short")
    return _shortage


#: (db, tenant_id, stock level id, percent of the low mark) -> what to buy.
LevelShort = Callable[[Session, UUID, UUID, int], ShortLine]

_level_short: LevelShort | None = None


def bind_level_short(level_short: LevelShort | None) -> None:
    global _level_short
    _one_giver("what is low", _level_short, level_short)
    _level_short = level_short


def level_short() -> LevelShort:
    if _level_short is None:
        raise Refused("stock is not installed: nothing says what is low")
    return _level_short


#: (db, tenant_id, material request id) -> who made it.
Asker = Callable[[Session, UUID, UUID], UUID | None]
_asker: Asker | None = None


def bind_asker(asker: Asker | None) -> None:
    global _asker
    _one_giver("who asked for material", _asker, asker)
    _asker = asker


def asked_by(db: Session, tenant_id: UUID, request_id: UUID) -> UUID | None:
    return None if _asker is None else _asker(db, tenant_id, request_id)


def bind_bills(
    bills: Callable[[Session, UUID, UUID], Sequence[str]] | None,
) -> None:
    """``(db, tenant_id, receipt or return id)`` to the numbers of the bills and
    credit notes naming it."""
    global _bills
    _bills = bills


def bind_billed(billed: Callable[[Session, UUID, UUID], Billed] | None) -> None:
    """``(db, tenant_id, order_id)`` to what is billed against the order."""
    global _billed
    _billed = billed


def bind_credit(
    credit: Callable[[Any, str, Sequence[tuple[UUID, Decimal]]], None] | None,
    uncredit: Callable[[Any, str, str], Sequence[tuple[Any, Any]]] | None,
) -> None:
    """``credit(ctx, return_number, [(order_line_id, quantity)])`` drafts the
    supplier's credit note; ``uncredit(ctx, return_number, right)`` gives the
    commands that take it back, run with the reversal's own under ``right``."""
    global _credit, _uncredit
    _credit, _uncredit = credit, uncredit


def bind_approval(approval: Approval | None) -> None:
    global _approval
    _approval = approval


def again(subject: str) -> str:
    """How a thing is sent round again, in the words on its button."""
    if subject.startswith("award"):
        return "press Choose again and choose the quote again"
    if subject == "change_order":  # it has no "Send back"
        return "refuse it and make another change"
    return "send it back and submit it again"


class _NoStep:
    """Without Approvals one person with the right approves, once, and the
    module's own rules still hold. An approval already asked of Approvals is not
    passed by one person."""

    def ask(
        self,
        ctx: Any,
        subject: str,
        record_id: UUID,
        content: str,
        key: str,
        note: str = "",
    ) -> str:
        return ""

    def approved(
        self,
        ctx: Any,
        subject: str,
        record_id: UUID,
        run: str | None,
        content: str,
        key: str,
    ) -> bool:
        if run:
            raise Refused(f"An approval was asked for this: {again(subject)}.")
        return True


_NO_STEP: Approval = _NoStep()


def _installed(point: str) -> bool:
    """Whether the module that declares ``point`` is in this application."""
    try:
        active_contributions(point)
    except ContributionError:
        return False
    return True


def _approvals_installed() -> bool:
    return _installed("approvals.processes")


def _stock_installed() -> bool:
    return _installed("inventory.purchase_drafts")


def second_person(ctx: Any, subject: str) -> bool:
    """Whether one's own ``subject`` is for somebody else to decide, as whoever
    approves says. One that can't say asks for nobody."""
    said = getattr(approval(), "second_person", None)
    return bool(said is not None and said(ctx, subject))


def default_approval(approval: Approval) -> None:
    """A link's approval, only where the application connected none."""
    global _approval
    if _approval is None:
        _approval = approval


def approval() -> Approval:
    if _approval is not None:
        return _approval
    # an amount limit lives in Approvals and never falls away without a word
    if _approvals_installed():
        _LOG.error(
            "Approvals is installed but not connected to purchasing, so nothing "
            "can be approved. Load dotmac_procurement.approvals_link where the "
            "application starts."
        )
        raise Refused("Approving isn't set up here. Ask an administrator.")
    return _NO_STEP


def default_bill_ports(
    bills: Callable[[Session, UUID, UUID], Sequence[str]],
    billed: Callable[[Session, UUID, UUID], Billed],
    credit: Callable[..., None],
    uncredit: Callable[..., Sequence[tuple[Any, Any]]],
) -> None:
    """Bills as whoever holds them says, each only where nothing else is bound:
    what a link brings; an application that knows more binds its own."""
    if _bills is None:
        bind_bills(bills)
    if _billed is None:
        bind_billed(billed)
    if _credit is None:
        bind_credit(credit, uncredit)


def require_bound() -> None:
    """At start: purchasing is not served half connected. Stock is asked for only
    where it is installed: an application may run without it, and then a receipt
    with a stock item is refused (``receiving``)."""
    stock_wanted = _stock_installed()
    missing = [
        name
        for name, bound in (
            ("bind_bills", _bills),
            ("bind_billed", _billed),
            ("bind_credit", _credit),
            ("bind_approval", _approval or not _approvals_installed() or None),
            *(
                (name, bound or not stock_wanted or None)
                for name, bound in (
                    ("bind_stock", _stock),
                    ("bind_shortage", _shortage),
                    ("bind_level_short", _level_short),
                    ("bind_asker", _asker),
                    ("bind_intake_account", _intake_account or _stock_account),
                )
            ),
        )
        if bound is None
    ]
    if missing:
        raise RuntimeError(
            f"dotmac-procurement: the application has not called {', '.join(missing)}"
        )


def credit(ctx: Any, number: str, lines: Sequence[tuple[UUID, Decimal]]) -> None:
    if _credit is not None:
        _credit(ctx, number, lines)


def uncredit(ctx: Any, number: str, right: str) -> Sequence[tuple[Any, Any]]:
    return () if _uncredit is None else _uncredit(ctx, number, right)


def stock() -> StockIntake | None:
    return _stock


def bills_naming(db: Session, tenant_id: UUID, document_id: UUID) -> Sequence[str]:
    return () if _bills is None else _bills(db, tenant_id, document_id)


def bills_known() -> bool:
    """Whether anything holds bills against orders."""
    return _billed is not None


def billed(db: Session, tenant_id: UUID, order_id: UUID) -> Billed:
    return Billed({}) if _billed is None else _billed(db, tenant_id, order_id)


__all__ = [
    "Approval",
    "Billed",
    "StockIntake",
    "StockLine",
    "bind_approval",
    "default_approval",
    "bind_billed",
    "bind_bills",
    "bind_credit",
    "bind_stock",
    "bind_stock_account",
    "default_bill_ports",
    "require_bound",
]
