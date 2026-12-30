"""The booking a command makes, and the one port the ledger answers.

The kernel keeps no accounts. An application with a ledger binds it once
(`bind_ledger`); a command that declares a `Booking` then books in its own save.
Whether a record is in the books is asked of the ledger (`Ledger.booked`), and
is a second fact beside the record's status, never worked out from it.

A booking that **must** happen takes the whole change with it when the ledger
refuses. One that **may wait** (a fact that already happened outside) is saved
without its entry and stays visible as not booked.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar, Protocol, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.exceptions import ConflictError, StartRefused
from dotmac_kernel.models import BookingOrder, BookingOrderSent

# an amount that waits to be booked is money: every change is said
audited()(BookingOrder)


class LedgerRefusal(ConflictError):
    """The ledger says no: the month is closed, an account is missing. The
    person reads the reason."""

    def __init__(self, *args: object) -> None:
        super().__init__(*args, code="not_booked")


class MonthRefused(LedgerRefusal):
    """The day's month takes no entry: another day may."""


@dataclass(frozen=True, slots=True)
class Line:
    #: None for a line that names a ``role`` instead.
    account_id: UUID | None = None
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    #: (dimension, value), by id.
    dimensions: tuple[tuple[UUID, UUID], ...] = ()
    #: What the account is for ("receivable"); the ledger finds the account.
    role: str = ""
    #: What chooses among a role's accounts, as (name, value): a tax code.
    keys: tuple[tuple[str, str], ...] = ()
    #: (owner, kind, document id) of the booked document this line pays off.
    #: In a foreign currency the ledger books the difference of the two rates.
    settles: tuple[str, str, UUID] | None = None
    #: (record kind, id) the line is for: a department. The ledger turns each
    #: into the value of the dimension that follows that kind, if one does.
    records: tuple[tuple[str, UUID], ...] = ()
    #: It asks for the account its ``settles`` document used for this role,
    #: whatever the role is set to today. Refused where that can't be told, or where
    #: the document still waits to be booked; where the opening balances hold it,
    #: today's account.
    as_settled: bool = False
    #: Left out of a command's fingerprint while at its default: a request of
    #: before it still answers the same (`commands._fingerprint`).
    at_default_left_out: ClassVar[tuple[str, ...]] = ("as_settled",)

    def __post_init__(self) -> None:
        if self.as_settled and (not self.role or self.settles is None):
            raise ValueError("a line asks for its settled document's account by role")
        if (self.account_id is None) == (not self.role):
            raise ValueError("a line names an account or a role")
        if self.role and not self.role.replace(".", "_").isidentifier():
            raise ValueError("a role is a plain name")
        if self.keys and not self.role:
            raise ValueError("only a role line has keys")
        if len(dict(self.keys)) != len(self.keys):
            raise ValueError("a key is said once")


@dataclass(frozen=True, slots=True)
class Entry:
    day: date
    currency: str
    #: The lines are in ``currency``.
    lines: tuple[Line, ...]
    #: The company's currency for one unit of ``currency``. None: the entry is
    #: in the company's currency, and a ledger takes no other without a rate.
    rate: Decimal | None = None
    #: Where the month of ``day`` is closed, the ledger posts it on the first
    #: open day; the entry keeps ``day``. False: it is refused there.
    may_post_later: bool = False
    #: It takes back something that is in the books through their opening
    #: balance only: the ledger books it against what that balance stood on.
    takes_back_opening: bool = False
    #: (owner, kind, id) of the document this takes back from another
    #: application: the ledger takes back what it booked beside that one, its
    #: currency difference.
    undoes: tuple[str, str, UUID] | None = None

    def __post_init__(self) -> None:
        rate = self.rate
        if rate is not None and not (
            isinstance(rate, Decimal) and rate.is_finite() and rate > 0
        ):
            raise ValueError("a rate is exact and above zero")
        for line in self.lines:
            amounts = (line.debit, line.credit)
            if not all(isinstance(a, Decimal) and a.is_finite() for a in amounts):
                raise ValueError("a line's amounts are exact")
            if min(amounts) < 0 or (line.debit > 0) == (line.credit > 0):
                raise ValueError("a line is one side, above zero")
        debit = sum((line.debit for line in self.lines), Decimal(0))
        credit = sum((line.credit for line in self.lines), Decimal(0))
        if not self.lines or debit != credit:
            raise ValueError("an entry's two sides are equal")


@dataclass(frozen=True, slots=True)
class BookedLine:
    """One line as it stands in the books, for what is shown before and after."""

    account_id: UUID | None
    #: The account's words, and the right that shows them ("": no name known).
    account: str
    right: str
    currency: str
    debit: Decimal
    credit: Decimal
    #: A cash or bank account: what credits one pays money out. ``None``: the
    #: ledger can't say.
    cash: bool | None = None
    #: The day the entry is dated.
    day: date | None = None


_OBSERVED: ContextVar[list[BookedLine] | None] = ContextVar("booked", default=None)


@contextmanager
def observed() -> Iterator[list[BookedLine]]:
    """The lines every booking inside writes, as the ledger says them."""
    held: list[BookedLine] = []
    token = _OBSERVED.set(held)
    try:
        yield held
    finally:
        _OBSERVED.reset(token)


def observe(ledger: Any, db: Session, document: Mapping[str, Any], entry: Any) -> None:
    """After a booking, for whoever is observing: the ledger's own lines, or,
    where it has none to say (accounting off), the entry's."""
    held = _OBSERVED.get()
    if held is None:
        return
    lines_of = getattr(ledger, "lines_of", None)
    found = lines_of(db, **document) if lines_of is not None else []
    held += found or [
        BookedLine(
            line.account_id,
            line.role,
            "",
            entry.currency,
            line.debit,
            line.credit,
            day=entry.day,
        )
        for line in entry.lines
    ]


class Ledger(Protocol):
    """What an application's ledger does for the road. Every call is part of the
    caller's save and never commits. ``owner``, ``kind`` and ``document_id`` name
    the document; the ledger keeps them with the entry."""

    def book(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        entry: Entry,
        actor_id: str,
        posting_day: date | None = None,
    ) -> str | None:
        """Book once per document. A line with a role is booked to the account
        the ledger keeps for it, or refused. Returns the entry's reference, or None when
        the order is kept and waits (accounting switched off). Raises
        `LedgerRefusal`. ``posting_day``: where the entry's own day takes no
        entries any more, the day it is posted."""

    def reverse(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        day: date,
        reason: str,
        actor_id: str,
    ) -> str | None:
        """Add the exact opposite of whatever stands under this document,
        pointing to it, dated ``day``; end an order still waiting. Returns the
        reversing entry's reference, or None when nothing was in the books.
        Raises `LedgerRefusal`, a closed month included. The original is never
        changed."""

    def not_booked(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        entry: Entry,
        reason: str,
        actor_id: str,
    ) -> None:
        """A booking that may wait was refused. Keep it where "not booked" is
        read, with the reason, until it is booked or the document reversed.
        Called after the refused attempt was rolled back, in the same save."""

    def booked(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
    ) -> str | None:
        """The reference of the entry that stands (not reversed), or None."""


@dataclass(frozen=True, slots=True)
class KeptOrder:
    """One order kept and not yet sent."""

    owner: str
    order_id: UUID
    kind: str
    document_id: UUID
    #: The entry, as its list keeps it.
    entry: Mapping[str, Any]
    #: "book", or "end": what was sent is taken back, on ``ended_on``. From
    #: `ended_before_sent` a "book" has an ``ended_on`` too.
    part: str = "book"
    ended_on: date | None = None
    #: What it takes back is in this app's own books, or was left to their
    #: opening balance: the reversal goes the same road, never into a total.
    here: bool = False
    #: What it takes back is in the books through their opening balance only.
    opening: bool = False
    #: The ids what it takes back is kept under: one of them left to the opening
    #: balance in the same press counts the same.
    takes_back: tuple[UUID, ...] = ()
    #: A sale: a closed month does not refuse it (`Entry.may_post_later`).
    may_post_later: bool = False
    #: When it was entered, and when its taking back was; None: not known.
    entered_at: datetime | None = None
    ended_at: datetime | None = None


#: (db, tenant, sent) -> the orders whose ids are not in ``sent``, a select.
OrderList = Callable[[Session, UUID, Any], Iterable[KeptOrder]]

_OWN_LISTS: dict[str, OrderList] = {}

#: (db, tenant) -> the orders taken back before they were sent.
EndedList = Callable[[Session, UUID], Iterable[KeptOrder]]

_OWN_ENDED: dict[str, EndedList] = {}


def keeps_own(owner: str, orders: OrderList, ended: EndedList | None = None) -> None:
    """The module ``owner`` keeps its orders in its own table: the keeper adds
    none for it, and `kept_not_sent` asks ``orders``. ``ended``: for
    `ended_before_sent`, where one of its documents is taken back without a
    document of its own."""
    _OWN_LISTS[owner] = orders
    if ended is None:
        _OWN_ENDED.pop(owner, None)
    else:
        _OWN_ENDED[owner] = ended


#: (db, tenant, entry) -> the entry as its owner would say it today.
Reword = Callable[[Session, UUID, Entry], Entry]

_REWORDS: dict[str, Reword] = {}
#: The one key whose value a rewording may change.
_TAX_KEY = "tax_code_id"


def rewords(owner: str, reword: Reword) -> None:
    """The module ``owner`` names records of another module by their word. An
    entry kept while nobody gave the word still names the id: `worded` asks
    ``reword`` for it when the entry is read again."""
    _REWORDS[owner] = reword


def worded(db: Session, tenant_id: UUID, owner: str, entry: Entry) -> Entry:
    """A kept ``entry`` as ``owner`` words it today. Only the name of a tax may
    change: anything else is refused here, whoever gives the word."""
    reword = _REWORDS.get(owner)
    if reword is None:
        return entry
    said = reword(db, tenant_id, entry)
    if _but_tax_names(said) != _but_tax_names(entry):
        raise ValueError(f"{owner!r} rewords more than the name of a tax")
    return said


def _but_tax_names(entry: Entry) -> Entry:
    lines = tuple(
        replace(
            line,
            keys=tuple(
                (name, "" if name == _TAX_KEY else value) for name, value in line.keys
            ),
        )
        for line in entry.lines
    )
    return replace(entry, lines=lines)


def _sent(tenant_id: UUID, owner: str, part: str) -> Any:
    return select(BookingOrderSent.order_id).where(
        BookingOrderSent.tenant_id == tenant_id,
        BookingOrderSent.owner == owner,
        BookingOrderSent.part == part,
    )


def kept_not_sent(db: Session, tenant_id: UUID) -> list[KeptOrder]:
    """What is kept and not yet sent, whoever keeps it."""
    found: list[KeptOrder] = []
    for owner, orders in sorted(_OWN_LISTS.items()):
        found += orders(db, tenant_id, _sent(tenant_id, owner, "book"))
    mine = BookingOrder.tenant_id == tenant_id
    owners = db.scalars(select(BookingOrder.owner).where(mine).distinct()).all()
    for owner in sorted(owners):
        booked = _sent(tenant_id, owner, "book")
        of_owner = (mine, BookingOrder.owner == owner)
        for row in db.scalars(
            select(BookingOrder).where(
                *of_owner,
                BookingOrder.ended_on.is_(None),
                BookingOrder.id.not_in(booked),
            )
        ):
            found.append(_kept(row, "book"))
        for row in db.scalars(
            select(BookingOrder).where(
                *of_owner,
                BookingOrder.ended_on.is_not(None),
                BookingOrder.id.in_(booked),
                BookingOrder.id.not_in(_sent(tenant_id, owner, "end")),
            )
        ):
            found.append(_kept(row, "end"))
    #: (owner, id) -> "here" (an entry of these books) and "open" (left to
    #: their opening balance)
    stays: dict[tuple[str, UUID], set[str]] = {}
    for owner, order_id, part in db.execute(
        select(
            BookingOrderSent.owner, BookingOrderSent.order_id, BookingOrderSent.part
        ).where(
            BookingOrderSent.tenant_id == tenant_id,
            BookingOrderSent.part.in_(("here", "open")),
        )
    ):
        stays.setdefault((owner, order_id), set()).add(part)
    return [_follows(db, tenant_id, o, stays) for o in found]


def ended_before_sent(db: Session, tenant_id: UUID) -> list[KeptOrder]:
    """What was kept and taken back again before it was sent anywhere. For books
    that begin here only: they have both entries, each on its own day, as if they
    had been there. Never for a total to others, who had neither."""
    found = [
        _kept(row, "book")
        for row in db.scalars(
            select(BookingOrder)
            .where(
                BookingOrder.tenant_id == tenant_id,
                BookingOrder.ended_on.is_not(None),
                ~select(BookingOrderSent.id)
                .where(
                    BookingOrderSent.tenant_id == tenant_id,
                    BookingOrderSent.owner == BookingOrder.owner,
                    BookingOrderSent.order_id == BookingOrder.id,
                    BookingOrderSent.part.in_(("book", "end")),
                )
                .exists(),
            )
            .order_by(BookingOrder.owner, BookingOrder.id)
        )
    ]
    for _, orders in sorted(_OWN_ENDED.items()):
        found += orders(db, tenant_id)
    return found


def _follows(
    db: Session,
    tenant_id: UUID,
    order: KeptOrder,
    stays: Mapping[tuple[str, UUID], set[str]],
) -> KeptOrder:
    """What a taking back takes back decides where it goes. A module with its own
    list of orders says so itself."""
    if order.part == "end":
        if (order.owner, order.order_id) in stays:
            return replace(order, here=True)
        return order
    # a taking back with an entry of its own: kind ``<kind>_reversal``, the same
    # document
    base = order.kind.removesuffix("_reversal")
    if base == order.kind or order.owner in _OWN_LISTS:
        return order
    kept_under = tuple(
        db.scalars(
            select(BookingOrder.id).where(
                BookingOrder.tenant_id == tenant_id,
                BookingOrder.owner == order.owner,
                BookingOrder.kind == base,
                BookingOrder.document_id == order.document_id,
            )
        )
    )
    parts: set[str] = set()
    for one in (order.document_id, *kept_under):
        parts |= stays.get((order.owner, one), set())
    return replace(
        order,
        here=bool(parts),
        opening=parts == {"open"},
        takes_back=kept_under,
    )


def mark_sent(db: Session, tenant_id: UUID, orders: Iterable[KeptOrder]) -> None:
    """In the save that sent them."""
    db.add_all(
        BookingOrderSent(
            tenant_id=tenant_id,
            owner=order.owner,
            order_id=order.order_id,
            part=order.part,
        )
        for order in orders
    )
    db.flush()


def _kept(row: BookingOrder, part: str) -> KeptOrder:
    return KeptOrder(
        row.owner,
        row.id,
        row.kind,
        row.document_id,
        row.entry,
        part,
        row.ended_on,
        entered_at=row.created_at,
        # nothing writes the row again once it has ended
        ended_at=None if row.ended_on is None else row.updated_at,
    )


def _keep_taking_back(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    reason: str,
    actor_id: str,
) -> None:
    """What the books themselves booked (marked ``here``) and is taken back
    while they are away is kept, so that it is reversed once they are back. It
    has no lines: the books have them."""
    held = db.scalar(
        select(BookingOrderSent.id).where(
            BookingOrderSent.tenant_id == tenant_id,
            BookingOrderSent.owner == owner,
            BookingOrderSent.order_id == document_id,
            BookingOrderSent.part == "here",
        )
    )
    if owner in _OWN_LISTS or held is None:
        return
    row = BookingOrder(
        tenant_id=tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        entry={"day": day.isoformat(), "currency": "", "rate": None, "lines": []},
        actor_ref=actor_id[:255],
        ended_on=day,
        ended_reason=reason,
    )
    db.add(row)
    db.flush()
    # booked already, and in no total
    db.add_all(
        BookingOrderSent(tenant_id=tenant_id, owner=owner, order_id=row.id, part=part)
        for part in ("book", "here")
    )
    db.flush()


class OrderKeeper:
    """The ledger of an application without accounting: it keeps what is to be
    booked and books nothing. Bind it like any ledger."""

    #: What a booking writes here, for a preview.
    writes = (BookingOrder,)

    def _row(
        self, db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
    ) -> BookingOrder | None:
        return db.scalar(
            select(BookingOrder).where(
                BookingOrder.tenant_id == tenant_id,
                BookingOrder.owner == owner,
                BookingOrder.kind == kind,
                BookingOrder.document_id == document_id,
            )
        )

    def book(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        entry: Entry,
        actor_id: str,
        posting_day: date | None = None,
    ) -> str | None:
        # a kept order holds no posting day: it is worked out when it is booked
        if owner in _OWN_LISTS:
            return None
        said = _as_said(entry)
        row = self._row(db, tenant_id, owner, kind, document_id)
        if row is None:
            db.add(
                BookingOrder(
                    tenant_id=tenant_id,
                    owner=owner,
                    kind=kind,
                    document_id=document_id,
                    entry=said,
                    actor_ref=actor_id[:255],
                )
            )
            db.flush()
        elif row.ended_on is not None:
            raise LedgerRefusal("It was taken back. Make the document again.")
        elif row.entry != said:
            raise LedgerRefusal("This document is kept with other content.")
        return None

    def not_booked(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        entry: Entry,
        reason: str,
        actor_id: str,
    ) -> None:
        """Nothing is ever refused to wait here, so nothing is added."""

    def reverse(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        day: date,
        reason: str,
        actor_id: str,
    ) -> str | None:
        row = self._row(db, tenant_id, owner, kind, document_id)
        if row is None:
            _keep_taking_back(
                db, tenant_id, owner, kind, document_id, day, reason, actor_id
            )
        elif row.ended_on is None:
            row.ended_on, row.ended_reason = day, reason
            db.flush()
        return None

    def booked(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
    ) -> str | None:
        return None


def _as_said(entry: Entry) -> dict[str, Any]:
    """The entry as text, whatever the order of its lines."""

    def number(value: Decimal) -> str:
        return format(value.normalize(), "f")

    return {
        "day": entry.day.isoformat(),
        "currency": entry.currency,
        "rate": None if entry.rate is None else number(entry.rate),
        # What a line pays off is a sixth part, only where it is said.
        "lines": sorted(
            [
                str(line.account_id or f"role:{line.role}"),
                number(line.debit),
                number(line.credit),
                sorted([str(a), str(b)] for a, b in line.dimensions),
                sorted([str(a), str(b)] for a, b in line.keys),
                *([] if line.settles is None else [[str(x) for x in line.settles]]),
                *([_AS_SETTLED] if line.as_settled else []),
            ]
            for line in entry.lines
        ),
    }


#: The seventh part of a kept line, only where `Line.as_settled`.
_AS_SETTLED = "as_settled"


def kept_lines(said: Mapping[str, object]) -> tuple[Line, ...]:
    """The lines of a kept entry as they were asked, in the order they are kept."""
    lines = []
    rows: Any = said["lines"]
    for name, debit, credit, dimensions, keys, *further in rows:
        role = name.removeprefix("role:") if name.startswith("role:") else ""
        settles = None
        if further:
            owner, kind, document = further[0]
            settles = (owner, kind, UUID(document))
        lines.append(
            Line(
                None if role else UUID(name),
                debit=Decimal(debit),
                credit=Decimal(credit),
                dimensions=tuple((UUID(a), UUID(b)) for a, b in dimensions),
                role=role,
                keys=tuple((a, b) for a, b in keys),
                settles=settles,
                as_settled=_AS_SETTLED in further[1:],
            )
        )
    return tuple(lines)


@dataclass(frozen=True)
class Booking:
    """What a command books: the document's kind, and either the entry it makes
    or that it reverses it."""

    kind: str
    #: From the locked rows, the input and the record; None books nothing.
    entry: Callable[[Any, Any, Any], Entry | None] | None = None
    may_wait: bool = False
    reverses: bool = False
    #: For a further booking of a command: the documents it is about, from the
    #: locked rows, the input and the record.
    of: Callable[[Any, Any, Any], Iterable[Any]] | None = None

    def __post_init__(self) -> None:
        if not self.kind.isidentifier():
            raise ValueError("name the kind of document")
        if (self.entry is None) != self.reverses:
            raise ValueError("a booking has an entry, or reverses")
        if self.reverses and self.may_wait:
            raise ValueError("a reversal is booked in the same save or not at all")


_ledger: Ledger | None = None
_in_command: ContextVar[bool] = ContextVar("dotmac_in_command", default=False)


@contextmanager
def command_running() -> Iterator[None]:
    """For `dotmac_kernel.commands` only: its command, with its ``then``."""
    token = _in_command.set(True)
    try:
        yield
    finally:
        _in_command.reset(token)


class _Guarded:
    """The bound ledger, which writes only while a command runs."""

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._ledger, name)
        if name in ("book", "reverse", "not_booked") and not _in_command.get():
            from dotmac_kernel.audit_record import StatusByAction

            raise StatusByAction(
                "A status changes by its actions only.", code="by_action"
            )
        return found


def bind_ledger(ledger: Ledger | None) -> None:
    """Once per process, by the application; None takes it away again."""
    global _ledger
    _ledger = ledger


_set_aside: Ledger | None = None


def set_books_aside() -> None:
    """The module that keeps the books is switched off: keep what is to be
    booked instead of writing into its books."""
    global _set_aside
    if _ledger is not None and not isinstance(_ledger, OrderKeeper):
        _set_aside = _ledger
    bind_ledger(OrderKeeper())


def take_books_back() -> None:
    """Undo `set_books_aside`; without one, nothing."""
    global _set_aside
    if _set_aside is not None:
        bind_ledger(_set_aside)
        _set_aside = None


def bound_ledger() -> Ledger:
    """The ledger. ``book``, ``reverse`` and ``not_booked`` are refused while no
    command runs, whatever ledger is bound."""
    if _ledger is None:
        raise LedgerRefusal("No ledger is installed.")
    return cast(Ledger, _Guarded(_ledger))


def has_books() -> bool:
    """Whether what is booked goes into books of this application: a ledger is
    bound and it isn't the keeper of what is still to be booked."""
    return _ledger is not None and not isinstance(_ledger, OrderKeeper)


#: ``(db, tenant_id) -> {bank account name: ledger account reference}``.
BankLedgerAccounts = Callable[[Session, UUID], Mapping[str, str]]
_bank_accounts: list[tuple[str, BankLedgerAccounts]] = []


def declare_bank_ledger_accounts(right: str, accounts: BankLedgerAccounts) -> None:
    """By whoever keeps bank accounts: the ledger account each books to. ``right``
    reads their names."""
    _bank_accounts[:] = [(right, accounts)]


_card_accounts: list[BankLedgerAccounts] = []


#: ``(db, tenant_id, keys) -> the account``, or None while it isn't set. ``keys``:
#: what the line says of itself ({"expense_category": "T-12"}), {} for none.
RoleAccount = Callable[[Session, UUID, Mapping[str, str]], "UUID | None"]
_role_accounts: dict[tuple[str, str], RoleAccount] = {}


def declare_role_account(owner: str, role: str, account: RoleAccount) -> None:
    """One role of ``owner`` whose account a module's own setting or record names
    (that of a line's category): the ledger asks it, and offers no second place to
    set it. A line without an answer is refused."""
    _role_accounts[(owner, role)] = account


def role_account(owner: str, role: str) -> RoleAccount | None:
    return _role_accounts.get((owner, role))


#: ``(db, tenant_id, account) -> its class``, None for no such account.
AccountClass = Callable[[Session, UUID, UUID], "str | None"]
_account_class: list[AccountClass] = []


def declare_account_class(reader: AccountClass) -> None:
    """By the ledger."""
    _account_class[:] = [reader]


def account_class(db: Session, tenant_id: UUID, account_id: UUID) -> str | None:
    """The class of a ledger account ("ASSET"); None where no ledger says. A
    ledger answers "" for an account it doesn't have."""
    return _account_class[0](db, tenant_id, account_id) if _account_class else None


def declare_card_ledger_accounts(accounts: BankLedgerAccounts) -> None:
    """By whoever keeps bank accounts: the ledger account each card books to."""
    _card_accounts[:] = [accounts]


def card_ledger_accounts(db: Session, tenant_id: UUID) -> dict[str, str]:
    """``{card account's name: ledger account}``: what is owed there is never
    cash, and is revalued like cash where it is in another currency."""
    if not _card_accounts:
        return {}
    return {n: ref for n, ref in _card_accounts[0](db, tenant_id).items() if ref}


#: ``(db, tenant_id) -> ledger account references`` nothing is revalued on.
UnrevaluedAccounts = Callable[[Session, UUID], Iterable[str]]
_unrevalued: list[UnrevaluedAccounts] = []


def declare_unrevalued_accounts(accounts: UnrevaluedAccounts) -> None:
    """By a module whose entries on an account are undone in another currency (a
    waiting account): its foreign figures are no foreign money held or owed."""
    if accounts not in _unrevalued:
        _unrevalued.append(accounts)


def unrevalued_accounts(db: Session, tenant_id: UUID) -> set[str]:
    return {ref for source in _unrevalued for ref in source(db, tenant_id)}


def clearing_refusal(db: Session, tenant_id: UUID, ref: str) -> str | None:
    """Why the ledger account ``ref`` can't be a module's own waiting account:
    None where it can, or where the ledger can't say."""
    ask: Any = getattr(_ledger, "clearing_refusal", None)
    return None if ask is None else ask(db, tenant_id=tenant_id, ref=ref)


@dataclass(frozen=True, slots=True)
class LedgerBalance:
    """An account in one currency, in that currency's own amounts, debit less
    credit."""

    #: Posted up to and on the day.
    balance: Decimal
    #: Dated up to the day and posted after it.
    later: Decimal
    #: What bookings not in the books would put on this account.
    not_booked: Decimal
    #: Bookings not in the books whose account isn't chosen yet.
    unnamed: int


@dataclass(frozen=True, slots=True)
class Compared:
    """One ledger account against what a bank or a provider says it holds.
    ``causes`` are each with their own sign and are never netted."""

    name: str
    currency: str
    as_of: date | None
    said: Decimal | None = None
    ledger: Decimal | None = None
    causes: tuple[tuple[str, Decimal], ...] = ()
    unexplained: Decimal | None = None
    #: Why nothing was compared; then the figures are None.
    problem: str = ""

    @property
    def difference(self) -> Decimal | None:
        if self.said is None or self.ledger is None:
            return None
        return self.ledger - self.said


def ledger_balance(
    db: Session, tenant_id: UUID, ref: str, currency: str, as_of: date
) -> LedgerBalance | None:
    """None where no ledger here can say (never taken as agreeing)."""
    ask: Any = getattr(_ledger, "balance", None)
    if ask is None:
        return None
    return ask(db, tenant_id=tenant_id, ref=ref, currency=currency, as_of=as_of)


def account_used(db: Session, tenant_id: UUID, ref: str) -> bool | None:
    """Whether any entry stands on the ledger account ``ref``, a draft's too;
    None where no ledger here can say (never taken as unused)."""
    ask: Any = getattr(_ledger, "account_used", None)
    return None if ask is None else ask(db, tenant_id=tenant_id, ref=ref)


def account_name(db: Session, tenant_id: UUID, ref: str) -> str:
    """The code and name the books give the account ``ref``; "" where no
    ledger here can say."""
    ask: Any = getattr(_ledger, "account_name", None)
    return "" if ask is None else ask(db, tenant_id=tenant_id, ref=ref)


def ledger_account_for(
    db: Session,
    tenant_id: UUID,
    owner: str,
    role: str,
    keys: tuple[tuple[str, str], ...],
) -> str | None:
    """The account a line of ``role`` goes to today, or None."""
    ask: Any = getattr(_ledger, "account_for", None)
    if ask is None:
        return None
    return ask(db, tenant_id=tenant_id, owner=owner, role=role, keys=keys)


def booked_debit_account(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    amount: Decimal,
) -> str | None:
    """The account the document's standing entry put ``amount`` on as a debit:
    what a later move takes it off again, whatever is set today. None where no
    ledger here holds one."""
    ask: Any = getattr(_ledger, "debited", None)
    if ask is None:
        return None
    return ask(
        db,
        tenant_id=tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        amount=amount,
    )


def booked_credit_account(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    amount: Decimal,
) -> str | None:
    """`booked_debit_account`, of the other side."""
    ask: Any = getattr(_ledger, "credited", None)
    if ask is None:
        return None
    return ask(
        db,
        tenant_id=tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        amount=amount,
    )


#: (role, its keys sorted by name): what a line was for.
Purpose = tuple[str, tuple[tuple[str, str], ...]]


def booked_accounts(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    lines: Sequence[Line],
) -> Mapping[Purpose, UUID] | None:
    """The account each role line of a booked document went to, by what it was for:
    ``("owed", ())``, ``("cost", (("expense_category", "T-12"),))``. ``lines``: the
    document's own. From its newest entry, standing or not. None where no ledger
    here holds one, or where the entry is not these lines; a purpose is missing where
    tax was netted. Never guessed: read None as "not known", not as today's account.
    Raises `LedgerRefusal` where two purposes have the same amount on two accounts:
    which is whose is known only of an entry made from what was kept."""
    ask: Any = getattr(_ledger, "accounts_used", None)
    if ask is None:
        return None
    found: Mapping[Purpose, UUID] | None = ask(
        db,
        tenant_id=tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        lines=lines,
    )
    return found


def bank_ledger_account_refs(db: Session, tenant_id: UUID) -> set[str]:
    """The ledger accounts the bank accounts book on."""
    if not _bank_accounts:
        return set()
    _, accounts = _bank_accounts[0]
    return {ref for ref in accounts(db, tenant_id).values() if ref}


def banks_not_cash(db: Session, tenant_id: UUID) -> tuple[str, tuple[str, ...]]:
    """The right and the names of the bank accounts whose ledger account doesn't
    count as cash: while there is one, a payment out can't be told from other
    bookings. A ledger that can't answer counts none of them as cash."""
    if not _bank_accounts:
        return "", ()
    right, accounts = _bank_accounts[0]
    held = {name: ref for name, ref in accounts(db, tenant_id).items() if ref}
    # the ledger's one answer, as banking's own check asks it
    ask: Any = getattr(_ledger, "cash_accounts", None)
    refs = tuple(held.values())
    cash = set() if ask is None else set(ask(db, tenant_id=tenant_id, refs=refs))
    unmarked = set(refs) - cash
    return right, tuple(sorted(n for n, ref in held.items() if ref in unmarked))


def ledger_writes() -> tuple[type, ...] | None:
    """What the bound ledger says a booking writes; ``None`` where it says
    nothing, ``()`` where none is bound."""
    if _ledger is None:
        return ()
    return getattr(_ledger, "writes", None)


def settle_ledger(books: str | None, commands: Iterable[Any]) -> str | None:
    """At composing. ``books`` is the composed module that keeps books: its
    ledger must be bound. Without one, what is to be booked is kept; what to
    say about that, or ``None``."""
    if books is not None:
        if _ledger is None or isinstance(_ledger, OrderKeeper):
            raise StartRefused(f"{books} keeps the books and no ledger is bound")
        return None
    if _ledger is not None and not isinstance(_ledger, OrderKeeper):
        return None
    bind_ledger(OrderKeeper())
    owners = sorted({c.module.code for c in commands if c.bookings()})
    if not owners:
        return None
    return (
        f"No module keeps the books: nothing is booked for {', '.join(owners)}; "
        "what is to be booked is kept."
    )


def require_ledger(commands: Iterable[Any]) -> None:
    """For the application's start: commands that book need a ledger."""
    if _ledger is None and (names := sorted(c.name for c in commands if c.bookings())):
        raise StartRefused(f"no ledger is bound and these book: {', '.join(names)}")


__all__ = [
    "Booking",
    "Compared",
    "LedgerBalance",
    "account_name",
    "account_used",
    "ledger_account_for",
    "ledger_balance",
    "bank_ledger_account_refs",
    "clearing_refusal",
    "banks_not_cash",
    "card_ledger_accounts",
    "declare_card_ledger_accounts",
    "declare_unrevalued_accounts",
    "unrevalued_accounts",
    "declare_bank_ledger_accounts",
    "Entry",
    "KeptOrder",
    "Ledger",
    "LedgerRefusal",
    "MonthRefused",
    "Line",
    "OrderKeeper",
    "EndedList",
    "OrderList",
    "Purpose",
    "booked_accounts",
    "ended_before_sent",
    "kept_lines",
    "keeps_own",
    "Reword",
    "rewords",
    "worded",
    "kept_not_sent",
    "mark_sent",
    "bind_ledger",
    "has_books",
    "bound_ledger",
    "command_running",
    "require_ledger",
    "set_books_aside",
    "settle_ledger",
    "take_books_back",
]
