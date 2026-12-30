"""The words of the daily total's message, each marked content or not.

Content is what the total says: two totals with the same content are the same
total. The others describe the message and may differ when it is made again.
An application that receives a word it does not know cannot tell whether it
changes the booking, so a new word is a new release of this package.

``DailyTotalMessage`` is the message as it travels. What comes in is an `object`
until `read_daily_total` has made of it a ``DailyTotalSaid``: what a booking reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Final, NotRequired, TypedDict
from uuid import UUID

DAILY_TOTAL_WORDS: Final[Mapping[str, bool]] = MappingProxyType(
    {
        "number": True,
        "owner": True,
        "day": True,
        "currency": True,
        "rate": True,
        "lines": True,
        "members": True,
        "checksum": False,
        # only where there is something to say
        "document": True,
        "settles": True,
        "takes_back": True,
        "undoes": True,
        "tax": True,
        # a sale is in it: a closed month does not refuse it there (D-671)
        "may_post_later": False,
    }
)

#: What a line's account begins with where it names a role.
ROLE_PREFIX: Final = "role:"


class DailyTotalMessage(TypedDict):
    """Every word of the message, as JSON carries it. Amounts are written out."""

    number: int
    owner: str
    day: str
    currency: str
    #: The company's currency for one unit; none in the company's own currency.
    rate: NotRequired[str | None]
    #: ``[role, debit, credit, dimensions, [[key, value], ...]]``
    lines: list[list[str | list[list[str]]]]
    #: ``[owner, kind, id, part]`` of each document in it.
    members: list[list[str]]
    checksum: NotRequired[str]
    #: ``[kind, id]`` where it is one foreign document by itself.
    document: NotRequired[list[str]]
    #: ``[line, owner, kind, id]`` of what a line pays off.
    settles: NotRequired[list[list[int | str]]]
    #: The numbers of the totals it takes documents back from.
    takes_back: NotRequired[list[int]]
    #: ``[kind, id]`` of the foreign document it takes back.
    undoes: NotRequired[list[str]]
    #: One list of figures for each tax and direction.
    tax: NotRequired[list[list[str | bool]]]
    may_post_later: NotRequired[bool]


class UnreadableTotal(ValueError):
    """It is no daily total: a word it needs is missing or is something else. Its
    sentence is shown to people and says nothing of what the message holds."""


@dataclass(frozen=True, slots=True)
class SaidDocument:
    owner: str
    kind: str
    id: UUID


@dataclass(frozen=True, slots=True)
class SaidLine:
    #: As said: ``role:`` and a role, or what the sender wrongly names instead.
    account: str
    debit: Decimal
    credit: Decimal
    keys: tuple[tuple[str, str], ...] = ()
    #: It names a dimension, which only its own books have.
    dimensioned: bool = False
    #: Every key has a word for a value.
    keys_are_words: bool = True
    pays_off: SaidDocument | None = None

    @property
    def role(self) -> str | None:
        """None: it names no role."""
        if self.dimensioned or not self.account.startswith(ROLE_PREFIX):
            return None
        return self.account.removeprefix(ROLE_PREFIX)


@dataclass(frozen=True, slots=True)
class DailyTotalSaid:
    """What a booking reads of the message. Its documents, their VAT and the totals
    it takes back from are read by their own readers; `read_daily_total` has seen
    that they can be read one way only."""

    number: int
    owner: str
    day: date
    currency: str
    rate: Decimal | None
    lines: tuple[SaidLine, ...]
    document: SaidDocument | None
    undoes: SaidDocument | None
    may_post_later: bool
    #: Words of the message this package lacks.
    unknown: tuple[str, ...]


def unknown_words(message: object) -> tuple[str, ...]:
    """The words this package lacks, whatever the rest of the message is."""
    said = message if isinstance(message, Mapping) else {}
    return tuple(sorted({str(word) for word in said} - set(DAILY_TOTAL_WORDS)))


def _list(value: object, what: str, length: int | None = None) -> list[object]:
    if not isinstance(value, list | tuple) or length not in (None, len(value)):
        raise UnreadableTotal(f"{what} of a daily total can't be read")
    return list(value)


def _number(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise UnreadableTotal(f"{what} of a daily total is no number")
    return int(value)


def _amount(value: object, what: str) -> Decimal:
    # a yes or no would count as 1, and a float is not what was written
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):
        raise UnreadableTotal(f"{what} of a daily total is no amount")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise UnreadableTotal(f"{what} of a daily total is no amount") from None
    if not amount.is_finite():
        raise UnreadableTotal(f"{what} of a daily total is no amount")
    return amount


def _document(owner: object, kind: object, ident: object) -> SaidDocument:
    return SaidDocument(str(owner), str(kind), UUID(str(ident)))


def _paid(value: object, lines: int) -> dict[int, SaidDocument]:
    """What each line pays off, by its place among the ``lines``."""
    paid: dict[int, SaidDocument] = {}
    for one in _list(value, "what it pays off"):
        at, owner, kind, ident = _list(one, "what it pays off", 4)
        if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at < lines:
            raise UnreadableTotal("a daily total pays off by a line it lacks")
        if at in paid:
            raise UnreadableTotal(f"a daily total says twice what line {at} pays off")
        paid[at] = _document(owner, kind, ident)
    return paid


def _yes_or_no(value: object, word: str) -> bool:
    if not isinstance(value, bool):
        raise UnreadableTotal(f"{word} of a daily total is no yes or no")
    return value


#: How many values one list of VAT figures has, and where: the day, whether the VAT
#: is taken back, and the first of its three amounts.
_FIGURES: Final = 10
_TAX_DAY: Final = 1
_TAX_BACK: Final = 6
_TAX_AMOUNTS: Final = 7


def _see_figures(value: object) -> None:
    """Taken for a yes, the word "false" would turn the VAT of a sale round."""
    for one in _list(value, "the VAT"):
        figure = _list(one, "the VAT", _FIGURES)
        date.fromisoformat(str(figure[_TAX_DAY]))
        _yes_or_no(figure[_TAX_BACK], "whether VAT is taken back")
        for amount in figure[_TAX_AMOUNTS:]:
            _amount(amount, "an amount of VAT")


def _see_numbers(value: object) -> None:
    """The text "12" would be totals 1 and 2."""
    for number in _list(value, "the totals it takes back from"):
        if isinstance(number, bool) or not isinstance(number, int):
            raise UnreadableTotal("a daily total takes back from a number that is none")


def _see_members(value: object) -> None:
    """Another word than these two would count as neither sold nor taken back."""
    for member in _list(value, "the documents"):
        if (
            isinstance(member, list | tuple)
            and len(member) == 4
            and member[3] not in ("book", "end")
        ):
            raise UnreadableTotal(
                "a document of a daily total is neither booked nor taken back"
            )


def _line(value: object, pays_off: SaidDocument | None) -> SaidLine:
    account, debit, credit, dimensions, keys = _list(value, "a line", 5)
    pairs = [_list(pair, "a key", 2) for pair in _list(keys, "the keys")]
    return SaidLine(
        account=str(account),
        debit=_amount(debit, "a debit"),
        credit=_amount(credit, "a credit"),
        keys=tuple((str(name), str(word)) for name, word in pairs),
        dimensioned=bool(dimensions),
        keys_are_words=all(isinstance(word, str) for _, word in pairs),
        pays_off=pays_off,
    )


def read_daily_total(message: object) -> DailyTotalSaid:
    """The message as a typed value, or `UnreadableTotal` (a `ValueError`). It
    judges the shape only: what may be booked is the receiver's question."""
    if not isinstance(message, Mapping):
        raise UnreadableTotal("a daily total is a list of words with values")
    said: dict[str, object] = {str(word): value for word, value in message.items()}
    try:
        return _read(said, unknown_words(message))
    except UnreadableTotal:
        raise
    except ValueError as why:  # a day, an id or a number that is none
        # not what it was: that is of the message, and this is shown to people
        raise UnreadableTotal(
            "a day, a number or an id of a daily total is none"
        ) from why


def _read(said: dict[str, object], unknown: tuple[str, ...]) -> DailyTotalSaid:
    for word in ("number", "owner", "day", "currency", "lines"):
        if word not in said:
            raise UnreadableTotal(f"a daily total says its {word}")
    owner = str(said["owner"])
    lines = _list(said["lines"], "the lines")
    paid = _paid(said.get("settles", ()), len(lines))
    _see_figures(said.get("tax", ()))
    _see_numbers(said.get("takes_back", ()))
    _see_members(said.get("members", ()))
    own, gone, rate = said.get("document"), said.get("undoes"), said.get("rate")
    return DailyTotalSaid(
        number=_number(said["number"], "the number"),
        owner=owner,
        day=date.fromisoformat(str(said["day"])),
        currency=str(said["currency"]),
        rate=None if rate is None else _amount(rate, "the rate"),
        lines=tuple(_line(line, paid.get(at)) for at, line in enumerate(lines)),
        document=(
            None if own is None else _document(owner, *_list(own, "its document", 2))
        ),
        undoes=(
            None
            if gone is None
            else _document(owner, *_list(gone, "what it takes back", 2))
        ),
        may_post_later=_yes_or_no(said.get("may_post_later", False), "may_post_later"),
        unknown=unknown,
    )


__all__ = [
    "DAILY_TOTAL_WORDS",
    "ROLE_PREFIX",
    "DailyTotalMessage",
    "DailyTotalSaid",
    "SaidDocument",
    "SaidLine",
    "UnreadableTotal",
    "read_daily_total",
    "unknown_words",
]
