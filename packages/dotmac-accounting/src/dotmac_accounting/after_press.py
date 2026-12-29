"""What stands once a press on daily totals has posted, asked before it is saved
(MF01).

Everything before a press reasons on what was told: numbers, marks, words. This
asks only what is there: the entries in the ledger, the figures in the VAT
register, and the documents of the totals those belong to. Two things have to hold
for the documents and the days that were touched, else nothing of it is saved:

* the totals that stand never take a document back more often than they sell it;
* the VAT of a sender's day stands in the ledger as it stands in the register, or
  as far apart as it did before the press.

What a total held may not have been kept, or may have been sold before these books:
of a document no other receipt speaks of nothing can be told here then, and what the
press asked before counts.
That it was sold before these books is not taken where what is here speaks against
it: a receipt that once held the sale, or every total the reversal names being here,
whole, without it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Text, any_, case, column, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY, JSON
from sqlalchemy.orm import Session

from dotmac_accounting import day_vat
from dotmac_accounting.models import ReceivedTotal
from dotmac_accounting.money_checks import Keyed
from dotmac_accounting.total_vat import register_name, tax_register

_ZERO: Final = Decimal(0)
#: (day, currency) of one sending application.
_Day = tuple[date | None, str]
#: (owner, id) of a document.
_Document = tuple[str, str]


#: Whoever is asked what stands of a total: the module `totals_restore`. It asks
#: Integration, which these books also load without, so its companion `totals_flow`
#: hands it over and nothing here imports it.
Kept = Any


def _each_total(rows: Iterable[ReceivedTotal]) -> list[ReceivedTotal]:
    """One receipt of each total, by whatever connection it came."""
    found: dict[str, ReceivedTotal] = {}
    for row in rows:
        if row.replaced_by is None:
            found.setdefault(register_name(row), row)
    return list(found.values())


# ── Documents ────────────────────────────────────────────────────────────────


def _said_members() -> Any:
    """Each document a receipt holds, as a row beside it: (owner, kind, id, part)."""
    said = ReceivedTotal.message["members"]
    held = case((func.json_typeof(said) == "array", said))
    return func.json_array_elements(held).table_valued(column("value", JSON))


def _holding(
    db: Session, tenant_id: UUID, documents: Iterable[_Document]
) -> list[ReceivedTotal]:
    """The receipts of any day that hold one of these documents, sold or taken
    back, also one another took the place of: one question to the database, which
    hands over only those."""
    row = ReceivedTotal
    member = _said_members()
    wanted = literal(sorted({ident for _, ident in documents}), ARRAY(Text))
    return list(
        db.scalars(
            select(row)
            .where(
                row.tenant_id == tenant_id,
                select(1).where(member.c.value[2].astext == any_(wanted)).exists(),
            )
            .order_by(row.received_at, row.number)
        )
    )


def _numbers(back: ReceivedTotal) -> set[int]:
    """Of the totals ``back`` says it takes a sale from."""
    said = (back.message or {}).get("takes_back")
    return (
        {one for one in said if type(one) is int} if isinstance(said, list) else set()
    )


def _named(
    kept: Kept, db: Session, tenant_id: UUID, back: ReceivedTotal
) -> list[ReceivedTotal]:
    """Every receipt under those numbers, of the same application: another one's
    number 2 says nothing of this one's."""
    numbers = _numbers(back)
    if not numbers:
        return []
    row = ReceivedTotal
    same = (
        kept.of_application(db, tenant_id, back.application)
        if back.application
        else (row.tenant_id == tenant_id, row.sender == back.sender)
    )
    return list(
        db.scalars(
            select(row).where(
                *same, row.currency == back.currency, row.number.in_(numbers)
            )
        )
    )


def _may_be_unknown(named: list[ReceivedTotal]) -> bool:
    """One of the totals a reversal names is here without its content."""
    return any(one.message is None and one.entry_n != 0 for one in named)


def _all_known(back: ReceivedTotal, named: list[ReceivedTotal]) -> bool:
    """Every total ``back`` names is here with its content: what none of them holds
    was not sold in one from before these books."""
    return (
        bool(named)
        and all(one.message is not None for one in named)
        and _numbers(back) == {one.number for one in named}
    )


@dataclass(frozen=True, slots=True)
class _Unsold:
    """A document taken back more often than it is sold."""

    back: ReceivedTotal
    ident: str
    #: The receipt that sold it; None: none here ever did.
    sale: ReceivedTotal | None
    #: One of its sales is there, for another reversal.
    again: bool

    def __str__(self) -> str:
        back, sale = self.back, self.sale
        named = f"Number {back.number} of {back.day} ({back.currency} {back.amount})"
        if sale is None:
            said = ", ".join(str(one) for one in sorted(_numbers(back)))
            return (
                f"{named} would take back document {self.ident}, which no total here "
                f"ever sold: number {said}, which it names, is here without it. The "
                "sender has to say that sale first."
            )
        again = " more than once" if self.again else ""
        return (
            f"{named} would take back document {self.ident}{again}, sold in number "
            f"{sale.number} of {sale.day}, which would not be in the books for it. Say "
            f"with 'Does it count?' that number {sale.number} counts and book it, or "
            f"that number {back.number} does not count and take it out."
        )


def _unsold(
    kept: Kept,
    db: Session,
    tenant_id: UUID,
    touched: set[_Document],
    *,
    backs: Callable[[ReceivedTotal], bool],
    sells: Callable[[ReceivedTotal], bool],
) -> _Unsold | None:
    """Which of these documents the totals that ``backs`` lets in take back though
    none that ``sells`` lets in sells it (any more, or as often). One that no receipt
    ever sold was sold before these books, unless every total the reversal names is
    here and known. A named total whose content was not kept excuses only a document
    that no receipt had sold when the reversal came."""
    if not touched:
        return None
    part = kept._documents_with
    every = _holding(db, tenant_id, touched)
    rows = _each_total(every)
    # what each receipt holds and how it stands, once: a total may have thousands of
    # documents (D-2398)
    ends = {row.id: part(row.message, "end") & touched for row in rows}
    books = {row.id: part(row.message, "book") & touched for row in every}
    standing = [row for row in rows if ends[row.id] and backs(row)]
    if not standing:
        return None
    selling = [row for row in rows if books[row.id]]
    booked = [row for row in selling if sells(row)]
    under = {row.id: _named(kept, db, tenant_id, row) for row in standing}
    for document in sorted(touched):
        by = [row for row in standing if document in ends[row.id]]
        sold = [row for row in booked if document in books[row.id]]
        if len(by) <= len(sold):
            continue
        # one another took the place of stands by that one, and is still proof
        told = [row for row in every if document in books[row.id]]
        # A named total without its content may have held the sale, but not where a
        # receipt had said it before the reversal came (P2).
        if any(_may_be_unknown(under[row.id]) for row in by) and not any(
            sale.received_at <= row.received_at for sale in told for row in by
        ):
            continue
        if not told:
            back = next((row for row in by if _all_known(row, under[row.id])), None)
            if back is None:
                continue
            return _Unsold(back, document[1], None, False)
        sale = next((row for row in reversed(selling) if row in told), told[-1])
        return _Unsold(by[-1], document[1], sale, bool(sold))
    return None


def without_a_sale(
    kept: Kept,
    db: Session,
    tenant_id: UUID,
    moved: Iterable[ReceivedTotal],
    sides: tuple[str, ...] = ("book", "end"),
) -> str:
    """Which document of ``moved`` the totals that stand take back though none that
    stands sells it; "": none. ``sides``: the documents of ``moved`` to ask of, those
    it sells and those it takes back."""
    found = _unsold(
        kept,
        db,
        tenant_id,
        {
            document
            for row in moved
            for side in sides
            for document in kept._documents_with(row.message, side)
        },
        backs=lambda row: bool(
            kept.own_entry(db, tenant_id, row) is not None
            or kept._vat_standing(db, tenant_id, row)
        ),
        sells=lambda row: kept.in_ledger(db, tenant_id, row),
    )
    return "" if found is None else str(found)


def _counts(row: ReceivedTotal) -> bool:
    """It counts, booked or not, so its VAT is in the register or shuts the filing by
    itself: nobody left it out, and it did not go out with nothing said since."""
    return row.counts is not False and bool(row.entry_n != 0 or row.held or row.counts)


def never_sold(kept: Kept, db: Session, tenant_id: UUID, back: ReceivedTotal) -> str:
    """The same of what counts, whether or not the ledger took it: what ``back`` takes
    back and no total that counts sells, so that the register is less that VAT though
    it never had it (N3a)."""
    found = _unsold(
        kept,
        db,
        tenant_id,
        kept._documents_with(back.message, "end"),
        backs=_counts,
        sells=_counts,
    )
    return "" if found is None else str(found)


def _taking_back(db: Session, tenant_id: UUID, last: date) -> list[ReceivedTotal]:
    """The receipts up to ``last`` that take a document back: one question to the
    database, which hands over only those."""
    row = ReceivedTotal
    member = _said_members()
    return list(
        db.scalars(
            select(row)
            .where(
                row.tenant_id == tenant_id,
                row.day <= last,
                row.counts.is_not(False),
                select(1).where(member.c.value[3].astext == "end").exists(),
            )
            .order_by(row.day, row.number, row.received_at)
        )
    )


def not_in_ledger(
    kept: Kept, db: Session, tenant_id: UUID, last: date
) -> list[ReceivedTotal]:
    """The totals up to ``last`` that count and take a sale back, and that no entry
    books: refused or waiting, and also one no job has looked at yet, whose VAT is in
    the register from its arrival on (P1)."""
    return [
        row
        for row in _each_total(_taking_back(db, tenant_id, last))
        if _counts(row) and not kept.in_ledger(db, tenant_id, row)
    ]


# ── The VAT of a day ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DayVat:
    """The VAT on sales of one sender's day as it stands."""

    ledger: Decimal
    register: Decimal
    #: Something of the day stands.
    stood: bool
    #: The content of one of its totals was not kept, which is in no sum here.
    unknown: bool
    #: A person's word is on one of its totals.
    worded: bool
    #: The names of its totals that count and don't stand whole.
    waiting: tuple[str, ...]
    #: The entry of one of its totals holds other VAT, on the accounts set for VAT now,
    #: than that total says.
    elsewhere: bool = False

    @property
    def apart(self) -> Decimal:
        return self.ledger - self.register


def _of_day(
    kept: Kept,
    db: Session,
    tenant_id: UUID,
    application: str,
    day: date | None,
    currency: str,
) -> list[ReceivedTotal]:
    """The receipts of one application's day in one currency."""
    row = ReceivedTotal
    return list(
        db.scalars(
            select(row)
            .where(
                *kept.of_application(db, tenant_id, application),
                row.day == day,
                row.currency == currency,
            )
            .order_by(row.number, row.received_at)
        )
    )


def _as_it_stands(
    kept: Kept, db: Session, tenant_id: UUID, rows: list[ReceivedTotal]
) -> DayVat | None:
    """``rows``: the totals of one day. None where none carries a figure: that VAT is
    entered by hand."""
    if not any(row.figures for row in rows):
        return None
    booked, brought, stood, waiting = _ZERO, _ZERO, False, []
    elsewhere = False
    for row in rows:
        if row.message is None:
            continue
        here = kept.in_ledger(db, tenant_id, row)
        figures = kept._vat_standing(db, tenant_id, row)
        held = kept.vat_in_ledger(db, tenant_id, row)
        booked += held
        elsewhere = elsewhere or (
            # one without an entry is not asked: it may be one that can't be read
            kept.own_entry(db, tenant_id, row) is not None
            and held != day_vat.vat_said([row])
        )
        brought += day_vat.on_sales(figures)
        stood = stood or here or bool(figures)
        missing = (kept._has_lines(row) and not here) or (
            bool(row.figures) and not row.vat_placed
        )
        if missing and row.entry_n != 0 and row.counts is not False:
            waiting.append(f"number {row.number} of {row.day}")
    unknown = any(row.message is None for row in rows)
    return DayVat(
        booked,
        brought,
        stood or unknown,
        unknown,
        any(row.counts is not None for row in rows),
        tuple(waiting),
        elsewhere,
    )


def vat_of_days(
    kept: Kept,
    db: Session,
    tenant_id: UUID,
    application: str,
    moved: Iterable[ReceivedTotal],
) -> dict[_Day, DayVat]:
    """The VAT of each day ``moved`` touches, as it stands now: asked before the
    first posting and once more after the last. Nothing without a tax register, nor
    of a day none of whose totals carries a figure: that VAT is entered by hand."""
    found: dict[_Day, DayVat] = {}
    if tax_register() is None:
        return found
    for day, currency in sorted({(o.day, o.currency) for o in moved}, key=str):
        rows = _each_total(_of_day(kept, db, tenant_id, application, day, currency))
        if (now := _as_it_stands(kept, db, tenant_id, rows)) is not None:
            found[day, currency] = now
    return found


def _of_period(
    db: Session, tenant_id: UUID, first: date, last: date
) -> list[ReceivedTotal]:
    """The receipts of every sender dated from ``first`` to ``last``."""
    row = ReceivedTotal
    return list(
        db.scalars(
            select(row)
            .where(row.tenant_id == tenant_id, row.day.between(first, last))
            .order_by(row.number, row.received_at)
        )
    )


def days_apart(
    kept: Kept, db: Session, tenant_id: UUID, first: date, last: date
) -> list[Keyed]:
    """Each day of a sender from ``first`` to ``last`` whose VAT stands otherwise in
    the ledger than in the register, for the close of a month (D-2407). Not a day of
    which a total still waits: what is not booked is said by itself. One the sender
    told apart is named too, for a person to say why. A return doesn't ask this: the
    VAT of a refused sale is due though the ledger has not got it."""
    if tax_register() is None:
        return []
    rows = _of_period(db, tenant_id, first, last)
    whose = {row.sender: row.application for row in rows if row.application}
    days: dict[tuple[str, date | None, str], list[ReceivedTotal]] = {}
    for row in rows:
        # one that names no application is its connection's
        by = row.application or whose.get(row.sender) or row.sender
        days.setdefault((by, row.day, row.currency), []).append(row)
    found = []
    for (by, day, currency), of_day in sorted(days.items(), key=str):
        each = _each_total(of_day)
        now = _as_it_stands(kept, db, tenant_id, each)
        if now is None or now.waiting or any(row.held for row in each):
            continue
        if not (now.apart or now.unknown):
            continue
        name = f"daily totals of {by}, {day}, {currency}"
        said = (
            f"VAT {now.ledger:,.2f} in the ledger, {now.register:,.2f} in the VAT "
            "register"
        )
        if now.elsewhere:
            said += (
                "; its VAT stands on an account that is not set for VAT now. Changed "
                "on purpose: close with a reason"
            )
        if now.unknown:
            said += "; what one of them held was not kept, so more can't be told"
        found.append(
            Keyed(
                f"{name}: {said}",
                day,
                now.apart,
                # both sides: the same difference can be of two others
                f"{name} {now.ledger.normalize():f}/{now.register.normalize():f}",
            )
        )
    return found


def _whole(was: DayVat, now: DayVat) -> bool:
    if now.apart == was.apart or not (now.apart or now.unknown):
        return True
    # its first booking: all the sender told of that day is in, no word is on it,
    # so what is apart is what the sender told apart
    return not (was.stood or now.worded or now.waiting)


def vat_apart(before: Mapping[_Day, DayVat], after: Mapping[_Day, DayVat]) -> str:
    """Which day the press would leave with other VAT in the ledger than in the
    register; "": none, or no further apart than it was."""
    for (day, currency), now in after.items():
        if _whole(before[day, currency], now):
            continue
        said = (
            f"The totals of {day} that would stand book VAT of {currency} "
            f"{now.ledger} and have {now.register} in the VAT register. "
        )
        if now.waiting:
            return said + (
                f"Not all of that day is in: {', '.join(now.waiting[:10])}. Book that "
                "first, or put its VAT in the register."
            )
        return said + (
            "One total carries the VAT of its whole day: let the totals of that day "
            "go or stay together."
        )
    return ""


def refused(
    kept: Kept,
    db: Session,
    tenant_id: UUID,
    application: str,
    moved: list[ReceivedTotal],
    before: Mapping[_Day, DayVat],
) -> str:
    """Why what stands after a press can't be saved; "": it can."""
    return without_a_sale(kept, db, tenant_id, moved) or vat_apart(
        before, vat_of_days(kept, db, tenant_id, application, moved)
    )


def one_booked(
    kept: Kept, db: Session, tenant_id: UUID, row: ReceivedTotal | None
) -> str:
    """The same of documents where one total was booked by itself: "Book again", the
    month button, the job and the first booking. Its VAT is placed apart from that
    entry and has its own outcome, so the day is not compared halfway."""
    said: Any = None if row is None else row.message
    if not kept._documents_with(said, "end"):
        return ""
    assert row is not None
    # what it sells only adds a sale, so only what it takes back is asked of
    return without_a_sale(kept, db, tenant_id, [row], ("end",))


__all__ = [
    "DayVat",
    "days_apart",
    "never_sold",
    "not_in_ledger",
    "one_booked",
    "refused",
    "vat_apart",
    "vat_of_days",
    "without_a_sale",
]
