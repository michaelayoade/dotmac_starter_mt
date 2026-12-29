"""The VAT of a sender's day stays whole after a restore (MF01).

One summed total of a day carries the VAT figures of every document of that day in
its currency; the others carry none. So the totals of a day that count must book
the VAT their figures bring to the register. A press that would leave them apart is
refused, with nothing changed, and so is the last word a day needs.

Three days are not held to that, and nothing is hidden by it. One whose difference
the press does not change: the sender told it so before the restore (a document
whose tax it never registered). One nobody here has booked anything of, told whole
by the sender, its lists read to the end and no word of a person on it: that is
booked as it comes, as any other day. And one none of whose totals carries a
figure, those left out included: that VAT is entered by hand.

The first of the three has an end: where what a day lacks is on a total that a
person's word leaves out, and that total doesn't stand, the day is not as it was
told. It is refused, until that total counts and its VAT is taken, or the ones that
lack it don't count either.

What a total held may not have been kept (one received before contents were). Then
its VAT is not known, which is never taken for equal: where such a one goes or
comes the word and the press are refused.

This is asked of what was told, before a word or a press and for its preview. What
the press then left standing is compared once more by `after_press`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final, Protocol

from dotmac_accounting import ledger
from dotmac_accounting.models import ReceivedTotal

_ZERO: Final = Decimal(0)
#: The side of a figure that is VAT on sales; what a customer withheld is kept
#: with the same figures and is not VAT of the day's sales.
_SALES: Final = "output"


class Told(Protocol):
    """What is asked here of the sender's totals (`totals_restore.View`)."""

    read: bool

    def totals(self) -> list[ReceivedTotal]: ...

    def counts(self, row: ReceivedTotal) -> bool | None: ...

    def stood(self, row: ReceivedTotal) -> bool: ...

    def asks(self, row: ReceivedTotal) -> str: ...

    def unread(self, row: ReceivedTotal) -> str: ...


def _tax_roles(owner: str) -> frozenset[str]:
    """The roles ``owner`` books VAT on its sales by."""
    known = ledger.own_ledger().catalogues
    if known is None or owner not in known.owners():
        return frozenset()
    roles = known.get(owner).roles.items()
    return frozenset(name for name, spec in roles if spec.tax_phase is not None)


def vat_said(rows: Iterable[ReceivedTotal]) -> Decimal:
    """The VAT on sales their lines say, for before the press; what stands in the
    ledger is asked of the entry (`totals_restore.vat_in_ledger`)."""
    found = _ZERO
    for row in rows:
        said: dict[str, Any] = row.message or {}
        for role, debit, credit, *_ in said.get("lines", ()):
            if role.removeprefix("role:") in _tax_roles(str(said.get("owner"))):
                found += Decimal(credit) - Decimal(debit)
    return found


def on_sales(figures: Iterable[Sequence[Any]]) -> Decimal:
    """The VAT on sales that figures of the register say."""
    return sum(
        (
            -Decimal(figure[8]) if figure[6] else Decimal(figure[8])
            for figure in figures
            if figure[5] == _SALES
        ),
        _ZERO,
    )


def _brought(rows: Iterable[ReceivedTotal]) -> Decimal:
    """The VAT on sales their figures bring to the register."""
    return on_sales(figure for row in rows for figure in row.figures or ())


def _apart(rows: Sequence[ReceivedTotal]) -> Decimal:
    return vat_said(rows) - _brought(rows)


def _left_out_brings(
    view: Told, rows: Sequence[ReceivedTotal], count: Sequence[ReceivedTotal]
) -> bool:
    """One left out by a person's word, that doesn't stand, brings exactly what those
    that count lack: apart without it, whole with it. The day was never whole, so
    "as it was" says nothing of it, and it would be filed without that VAT
    (D-2397)."""
    return _apart(count) != 0 and any(
        one.counts is False and not view.stood(one) and _apart([*count, one]) == 0
        for one in rows
        if one not in count
    )


def _why(view: Told, day: date | None, currency: str, rows: list[ReceivedTotal]) -> str:
    count = [one for one in rows if view.counts(one) is not False]
    # what stands now, never what was only received, held or refused (L1)
    before = [one for one in rows if view.stood(one)]
    come = [one for one in count if one not in before]
    gone = [one for one in before if one not in count]
    unknown = [one for one in (*come, *gone) if one.message is None]
    if unknown:
        return (
            f"What number {unknown[0].number} of {day} held was not kept, so whether "
            f"the VAT of that day in {currency} stays whole can't be told. Nothing "
            "was done."
        )
    kept = all(one.message is not None for one in count)
    # one left out counts too: its figures are of the whole day (D-2357)
    if kept and not any(one.figures for one in rows):
        return ""  # entered by hand
    if _apart(come) == _apart(gone) and not (
        kept and _left_out_brings(view, rows, count)
    ):
        return ""  # as whole as it was
    if kept and not _apart(count):
        return ""
    if view.read and not before and all(one.counts is None for one in rows):
        return ""
    return (
        f"The totals of {day} in {currency} that would count book VAT of "
        f"{vat_said(count)} and bring {_brought(count)} to the register: one total "
        "carries the VAT of its whole day. Nothing was done. Let the totals of that "
        "day go or stay together."
    )


def split(view: Told, group: Iterable[ReceivedTotal], *, said: bool = False) -> str:
    """Why the days ``group`` touches would not keep their VAT whole; "": they do.
    ``said``: after a word, which posts nothing. A day is judged then once none of
    its totals asks anything any more, so that two words can make it whole
    (D-2360); until then its line stays open and nothing is filed. The press always
    judges."""
    for day, currency in sorted({(o.day, o.currency) for o in group}, key=str):
        rows = [
            one for one in view.totals() if (one.day, one.currency) == (day, currency)
        ]
        if said and any(view.asks(one) for one in rows):
            continue
        # what can't be read stands nowhere and brings nothing (D-2491)
        rows = [one for one in rows if not view.unread(one)]
        if why := _why(view, day, currency, rows):
            return why
    return ""


__all__ = ["on_sales", "split", "vat_said"]
