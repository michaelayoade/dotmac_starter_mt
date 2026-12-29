"""What the owner of a table that is no record of its own says of it, by hand.

Claim liabilities, receipts, adjustment lines: nothing declares who reads or
writes such a table, and it can't be taken from the record above (another
command writes it, under another right). The owner says it next to the model:

    say(ClaimLiability,
        read=("expenses.claims.read",),           # what its pages really ask
        written_by=("expenses.expense_claim.book",),  # commands, jobs, handlers
        sees="a person their own claim")         # or STAFF

    say(PostingIntake, written_by=("accounting.intake",), shown=False)

The relationship register reads it and marks each answer "by hand": it checks
that the names exist, not that they are all of them. Nothing at run time reads
it, so it grants and narrows nothing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

#: For ``written_by=``: a table kept and read that no code writes any longer.
#: It stands alone, and the register reads the packages' code to believe it.
NOTHING: Final = "nothing writes it any more"
#: The code narrows the rows to no one person, and nobody outside staff sees one.
STAFF: Final = "nobody outside staff"


#: For ``read=``: rows of many kinds of record, each shown under its own right.
OF_THE_RECORD: Final = "the right of the record it belongs to"
_ENTRY: Final = "each entry's own right at "


def entry_right(point: str) -> str:
    """For ``read=``: each row under the right its entry at ``point`` names."""
    return _ENTRY + point


def point_of(read: str) -> str:
    """The point an `entry_right` names, else ""."""
    return read.removeprefix(_ENTRY) if read.startswith(_ENTRY) else ""


_LINK: Final = "whoever has the link: "


def by_link(shows: str, *, ends: str) -> str:
    """For ``sees=``: a page an outsider opens by a link. ``shows``: what the
    link opens, and nothing else of the record; ``ends``: when it stops working.
    Never for a table whose rows also hold other people's data. ``read=`` names
    the staff's right, or is left out where no staff page shows the table."""
    if not (shows.strip() and ends.strip()):
        raise ValueError("say what the link shows and when it ends")
    return f"{_LINK}{shows.strip()}, nothing else; the link ends {ends.strip()}"


@dataclass(frozen=True)
class TableWords:
    model: type
    #: The rights the pages and downloads that show it ask; ``()``: not shown.
    read: tuple[str, ...]
    #: The commands, declared actions, jobs and event handlers that write it; a
    #: write that none of them names, as ``dotmac_x.module:function``, which is
    #: counted apart as said and not enforced.
    written_by: tuple[str, ...]
    #: Whom the code narrows it to; no default where the table is shown.
    sees: str
    shown: bool
    #: When its rows are removed, for a table that is no record. "": never
    #: said. Nothing at run time reads it.
    goes: str = ""


_SAID: dict[str, TableWords] = {}


def _name(model: Any) -> str:
    return str(model.__table__.fullname)


def say(
    model: type,
    *,
    written_by: tuple[str, ...],
    read: tuple[str, ...] = (),
    sees: str = "",
    shown: bool = True,
    goes: str = "",
) -> None:
    """Say it once for ``model``. ``shown=False``: no page or download shows it,
    only its module's own code reads it. ``goes``: when its rows are removed,
    for a table that is no record and whose rows may be removed."""
    words = TableWords(model, read, written_by, sees.strip(), shown, goes.strip())
    if words.goes:
        _may_go(model)
    if isinstance(read, str) or isinstance(written_by, str):
        raise TypeError("read and written_by are tuples of names")
    if not written_by:
        raise ValueError(f"{_name(model)}: say what writes it")
    if NOTHING in written_by and written_by != (NOTHING,):
        raise ValueError(f"{_name(model)}: {NOTHING!r} stands alone")
    if shown and not (words.sees and (read or words.sees.startswith(_LINK))):
        raise ValueError(f"{_name(model)}: say the right and who sees, or shown=False")
    if not shown and read:
        raise ValueError(f"{_name(model)}: a table shown nowhere has no read right")
    held = _SAID.setdefault(_name(model), words)
    if held != words:
        raise ValueError(f"{_name(model)}: said twice, differently")


def _may_go(model: Any) -> None:
    from dotmac_kernel.doctype import kind_of
    from dotmac_kernel.write_rules import _NEVER

    table = model.__table__
    if kind_of(table) is not None:
        raise ValueError(f"{_name(model)}: a record's definition says how it ends")
    if table.name in _NEVER:
        raise ValueError(f"{_name(model)}: its rows are never removed")


def said(table: Any) -> TableWords | None:
    """What is said of the SQLAlchemy ``table``."""
    return _SAID.get(str(table.fullname))


__all__ = [
    "NOTHING",
    "OF_THE_RECORD",
    "STAFF",
    "TableWords",
    "by_link",
    "entry_right",
    "point_of",
    "say",
    "said",
]
