"""The accounts a booked document's lines went to, by what each line was for.

An entry in the books has accounts and no roles. The lines it was asked with are
laid beside it, in the one order it is written in (`written_order`); where they
don't fit, amount by amount and side by side, nothing is answered.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.booking import LedgerRefusal, Line, Purpose, kept_lines
from dotmac_kernel.models import BookingOrder, BookingOrderSent
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting.models import (
    Account,
    AccountCategory,
    JournalEntry,
    JournalLine,
)
from dotmac_accounting.opening_marks import left_to_opening
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleSpec
from dotmac_accounting.service import BOOKED_LIKE
from dotmac_accounting.written_order import written_order


def purpose_of(line: Line) -> Purpose:
    return line.role, tuple(sorted(line.keys))


def booked_entry(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> JournalEntry | None:
    """The newest entry this document was booked as, standing or not."""
    return db.scalar(
        select(JournalEntry)
        .where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == owner,
            JournalEntry.source_document_kind == kind,
            JournalEntry.source_document_id == str(document_id),
            JournalEntry.source_version.like(BOOKED_LIKE),
        )
        .order_by(
            func.length(JournalEntry.source_version).desc(),
            JournalEntry.source_version.desc(),
        )
        .limit(1)
    )


@dataclass(frozen=True, slots=True)
class _Booked:
    account_id: UUID
    debit: Decimal
    credit: Decimal


def _booked_lines(db: Session, tenant_id: UUID, entry: JournalEntry) -> list[_Booked]:
    rows = db.execute(
        select(JournalLine.account_id, JournalLine.debit, JournalLine.credit)
        .where(JournalLine.tenant_id == tenant_id, JournalLine.journal_id == entry.id)
        .order_by(JournalLine.line_number)
    )
    return [_Booked(account_id, debit, credit) for account_id, debit, credit in rows]


#: Purposes and accounts of equal amounts of which nobody can say which is whose.
_Doubt = tuple[set[Purpose], set[UUID]]


def _in_order(
    lines: Sequence[Line], booked: Sequence[_Booked]
) -> dict[Purpose, UUID] | None:
    """What each role line stands beside; None where one doesn't fit."""
    found: dict[Purpose, UUID] = {}
    for line, held in zip(lines, booked, strict=True):
        if (line.debit, line.credit) != (held.debit, held.credit):
            return None
        if line.account_id is not None:
            if line.account_id != held.account_id:
                return None
        elif found.setdefault(purpose_of(line), held.account_id) != held.account_id:
            return None
    return found


def _by_amount(
    lines: Sequence[Line], booked: Sequence[_Booked], doubts: list[_Doubt]
) -> dict[Purpose, UUID] | None:
    """The same where nothing says the order ``lines`` were booked in: by their
    amounts alone. Equal amounts of two purposes on two accounts are a doubt."""
    there: dict[tuple[Decimal, Decimal], list[UUID]] = {}
    for held in booked:
        there.setdefault((held.debit, held.credit), []).append(held.account_id)
    asked: dict[tuple[Decimal, Decimal], list[Purpose]] = {}
    for line in lines:
        side = (line.debit, line.credit)
        if line.account_id is None:
            asked.setdefault(side, []).append(purpose_of(line))
        elif line.account_id in there.get(side, ()):
            there[side].remove(line.account_id)
        else:
            return None
    found: dict[Purpose, UUID] = {}
    if any(len(there[side]) != len(asked.get(side, ())) for side in there):
        return None
    for side, purposes in asked.items():
        accounts = set(there.get(side, ()))
        if len(accounts) > 1 and len(set(purposes)) > 1:
            doubts.append((set(purposes), accounts))
            continue
        if len(accounts) != 1:
            return None
        (account,) = accounts
        for purpose in purposes:
            if found.setdefault(purpose, account) != account:
                return None
    return found


def _taxed(line: Line, catalogue: RoleCatalogue | None) -> bool:
    spec = None if catalogue is None else catalogue.roles.get(line.role)
    return spec is not None and spec.tax_phase is not None


def accounts_used(
    db: Session,
    tenant_id: UUID,
    catalogue: RoleCatalogue | None,
    document: tuple[str, str, UUID],
    lines: Sequence[Line],
) -> dict[Purpose, UUID] | None:
    """What each role line of ``lines`` was booked on. None where the document has
    no entry, or its entry is not these lines. An entry made from what was kept has
    the order kept, so equal amounts are told apart; of a document booked at once
    they are refused in words, for the order given here proves nothing. A tax line
    is answered only where it can't have been netted."""
    entry = booked_entry(db, tenant_id, *document)
    if entry is None:
        return None
    kept = _kept_as(db, tenant_id, document)
    if kept is not None:
        if Counter(map(_whole, kept)) != Counter(map(_whole, lines)):
            return None
        lines = kept
    booked = _booked_lines(db, tenant_id, entry)
    first, by_role = written_order(lines)
    doubts: list[_Doubt] = []

    def fits(asked: Sequence[Line]) -> dict[Purpose, UUID] | None:
        if len(first) + len(asked) > len(booked):
            return None
        head, rest = booked[: len(first)], booked[len(first) :][: len(asked)]
        if kept is not None:
            return _in_order([*first, *asked], [*head, *rest])
        here: list[_Doubt] = []
        named, others = _by_amount(first, head, here), _by_amount(asked, rest, here)
        if named is None or others is None:
            return None
        doubts.extend(here)
        return named | others

    plain = [line for line in by_role if not _taxed(line, catalogue)]
    as_asked = fits(by_role) if len(first) + len(by_role) == len(booked) else None
    # tax due at once was netted, and stands last
    netted = as_asked if len(plain) == len(by_role) else fits(plain)
    if doubts:
        raise _which_is_whose(db, tenant_id, document, doubts[0])
    if as_asked is None or netted is None:
        return as_asked if netted is None else netted
    return {what: one for what, one in netted.items() if as_asked.get(what) == one}


def _which_is_whose(
    db: Session, tenant_id: UUID, document: tuple[str, str, UUID], doubt: _Doubt
) -> LedgerRefusal:
    owner, kind, document_id = document
    purposes, accounts = doubt
    said = sorted(
        " ".join((role.replace("_", " "), *(value for _, value in keys)))
        for role, keys in purposes
    )
    return LedgerRefusal(
        f"{owner} {kind.replace('_', ' ')} {document_id} has the same amount for "
        f"{' and '.join(said)}, on {' and '.join(_codes(db, tenant_id, accounts))}: "
        "nobody can say which is whose. The line must name its account."
    )


def _codes(db: Session, tenant_id: UUID, accounts: set[UUID]) -> list[str]:
    return list(
        db.scalars(
            select(Account.code)
            .where(Account.tenant_id == tenant_id, Account.id.in_(accounts))
            .order_by(Account.code)
        )
    )


def _whole(line: Line) -> tuple[UUID | None, Purpose, Decimal, Decimal]:
    return line.account_id, purpose_of(line), line.debit, line.credit


#: The part of a mark that says: this order's entry was made from what was kept.
_FROM_KEPT: Final = "kept"


def note_made_from_kept(
    db: Session, tenant_id: UUID, document: tuple[str, str, UUID]
) -> None:
    """In the save in which "Book what was kept" makes the entry: its lines stand in
    the order that was kept. A module that keeps its orders itself has none here."""
    owner, kind, document_id = document
    order_id = db.scalar(
        select(BookingOrder.id).where(
            BookingOrder.tenant_id == tenant_id,
            BookingOrder.owner == owner,
            BookingOrder.kind == kind,
            BookingOrder.document_id == document_id,
        )
    )
    if order_id is not None:
        db.add(
            BookingOrderSent(
                tenant_id=tenant_id, owner=owner, order_id=order_id, part=_FROM_KEPT
            )
        )
        db.flush()


def _kept_as(
    db: Session, tenant_id: UUID, document: tuple[str, str, UUID]
) -> tuple[Line, ...] | None:
    """The kept lines, only where the entry was made from them. A document that was
    kept and then booked at once has the order it was asked in then."""
    owner, kind, document_id = document
    said = db.scalar(
        select(BookingOrder.entry)
        .join(
            BookingOrderSent,
            (BookingOrderSent.tenant_id == BookingOrder.tenant_id)
            & (BookingOrderSent.owner == BookingOrder.owner)
            & (BookingOrderSent.order_id == BookingOrder.id)
            & (BookingOrderSent.part == _FROM_KEPT),
        )
        .where(
            BookingOrder.tenant_id == tenant_id,
            BookingOrder.owner == owner,
            BookingOrder.kind == kind,
            BookingOrder.document_id == document_id,
        )
    )
    return None if said is None or not said["lines"] else kept_lines(said)


def as_settled(
    db: Session, tenant_id: UUID, catalogue: RoleCatalogue, line: Line
) -> UUID | None:
    """The account of a line that asks for the one its settled document used
    (`Line.as_settled`). None where that document is in the opening balances: today's
    rule answers. Refused where it still waits to be booked, and where its entry has
    more than one that could be meant."""
    assert line.settles is not None
    entry = booked_entry(db, tenant_id, *line.settles)
    if entry is None:
        owner, kind, document_id = line.settles
        if left_to_opening(db, tenant_id, owner, document_id):
            return None
        raise LedgerRefusal(
            f"{owner} {kind.replace('_', ' ')} {document_id} is not in the books yet, "
            f"so nobody can tell which account {line.role.replace('_', ' ')} is on: "
            "book it first."
        )
    kept = _kept_as(db, tenant_id, line.settles)
    used = (
        None
        if kept is None or line.settles[0] != catalogue.owner
        else accounts_used(db, tenant_id, catalogue, line.settles, kept)
    )
    if used:
        exact = used.get(purpose_of(line))
        if exact is not None:
            return exact
        found = {account for (role, _), account in used.items() if role == line.role}
        if found:
            return _only(db, tenant_id, line, found)
    spec = catalogue.roles.get(line.role)
    if spec is None:
        return None  # refused by name further on
    return _only(db, tenant_id, line, _opposite(db, tenant_id, entry, line, spec))


def _opposite(
    db: Session, tenant_id: UUID, entry: JournalEntry, line: Line, spec: RoleSpec
) -> set[UUID]:
    """The accounts on the side this line takes off again that its role may have."""
    side = JournalLine.credit if line.debit else JournalLine.debit
    rows = db.execute(
        select(JournalLine.account_id, AccountCategory.account_class)
        .join(
            Account,
            (Account.tenant_id == JournalLine.tenant_id)
            & (Account.id == JournalLine.account_id),
        )
        .join(
            AccountCategory,
            (AccountCategory.tenant_id == Account.tenant_id)
            & (AccountCategory.id == Account.category_id),
        )
        .where(
            JournalLine.tenant_id == tenant_id,
            JournalLine.journal_id == entry.id,
            side > 0,
        )
    )
    return {account for account, kind in rows if spec.admits_class(kind)}


def _only(db: Session, tenant_id: UUID, line: Line, found: set[UUID]) -> UUID:
    if len(found) == 1:
        return next(iter(found))
    assert line.settles is not None
    owner, kind, document_id = line.settles
    said = line.role.replace("_", " ")
    paid = f"{owner} {kind.replace('_', ' ')} {document_id}"
    if not found:
        raise LedgerRefusal(
            f"The entry of {paid} has no account that {said} could be taken off."
        )
    raise LedgerRefusal(
        f"The entry of {paid} has more than one account that could be {said}: "
        f"{', '.join(_codes(db, tenant_id, found))}. The line must name one."
    )


__all__ = [
    "accounts_used",
    "as_settled",
    "booked_entry",
    "purpose_of",
]
