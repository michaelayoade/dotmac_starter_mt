"""Daily totals after the sending application was restored from a backup (D-1806,
MF01).

The sender's count went back with it: the totals it makes again come under new
numbers and new ids, and numbers it had used come back for other days. After a
person has confirmed the restore, what it still has comes again first, under its
own ids. A total received before the confirm that does not come again is gone at
the sender; that is certain once its number came again under another id, or
every list of the sender has been read to its end. Until then it is not known.

The rule: a total stands in the ledger and in the VAT register exactly when it
counts. It counts while the sender says it, unless a person said otherwise
(``ReceivedTotal.counts``). Nothing here posts: where what stands is not what
counts, the total is listed with what is not booked, and a person's press puts
its whole group right (`totals_flow`). A new total holding the same documents
with the same amounts takes a lost one's place by itself; then nothing changes.

Until a person has compared what was restored and pressed "Compared and ready",
every total of a day up to the restore that isn't exactly one already known
waits for a person. Afterwards one waits that shares a document or a day with a
total not told again that stands or may stand, or with one a person gave a word
on: the new one ends that word. What a total's entry is, is read from the number
its receipt keeps; what counts is worked out afresh each time, so any number of
restores gives the same.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_integration import (
    connections_of,
    connections_of_application,
    present_mark,
    read_connections,
    recovering,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import person_asking, running_job
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_strict,
)
from dotmac_posting_contracts import DailyTotalSaid, read_daily_total
from sqlalchemy import cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from dotmac_accounting import after_press, day_vat, ledger
from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.ledger import own_ledger
from dotmac_accounting.models import (
    NOT_CONTENT,
    ControlFigureReceived,
    JournalEntry,
    JournalLine,
    ReceivedTotal,
    RefusedBooking,
    TotalBookingNothing,
    received_before,
)
from dotmac_accounting.posting_settings import DOMAIN
from dotmac_accounting.refused_entry import entry_from
from dotmac_accounting.roles import accounts_of_roles
from dotmac_accounting.service import BOOKED_LIKE, open_refusals
from dotmac_accounting.total_vat import (
    register_name,
    retired_before,
    tax_register,
    vat_of,
    words,
)

_FLOW: Final = "daily_totals"
_WAITS_TO_BE_JUDGED: Final = "kept until the sender's lists are read"
_LISTED: Final = "open after a restore of the sender"
#: Listed because no connection read the sender: ends with a connection again.
_STRANDED: Final = "open, no connection reads the sender"
#: Listed because it waited too long for the sender's lists; judged when read.
_LATE: Final = "open, waited too long for the sender's lists"
_OPEN: Final = (_LISTED, _STRANDED, _LATE)
_OLD: Final = (
    "It was received before the sender was restored and has not been told again: "
    "nothing books it by itself."
)
#: What a total asks of a person: to be booked, to be taken out, or first a word
#: whether it counts.
BOOK: Final = "book"
OUT: Final = "out"
ASK: Final = "ask"
#: Days a total waits for the sender's lists before it is listed for a person.
WAIT_DAYS: Final = SettingSpec(
    domain=DOMAIN,
    key="restore_wait_days",
    value_type=SettingValueType.integer,
    default=2,
    min_value=0,
    label="Days a total waits after a restore before a person is asked",
    description=(
        "After a restore of the sending application, how long a total may wait "
        "for its lists to be read before it is listed for a person."
    ),
)
register_specs((WAIT_DAYS,))


def _ident(row: ReceivedTotal) -> str | None:
    """The sender's own id of it, as last told."""
    return row.told_id or row.total_id


def _applications(db: Session, tenant_id: UUID) -> list[str]:
    row = ReceivedTotal
    return sorted(
        db.scalars(
            select(row.application)
            .where(row.tenant_id == tenant_id, row.application.is_not(None))
            .distinct()
        ).all()
    )


def of_application(db: Session, tenant_id: UUID, application: str) -> tuple:
    """The receipts of one sending application, by whatever connection."""
    row = ReceivedTotal
    senders = [
        str(one) for one in connections_of_application(db, tenant_id, application)
    ]
    return (
        row.tenant_id == tenant_id,
        (row.application == application)
        | (row.application.is_(None) & row.sender.in_(senders)),
    )


def _rows(
    db: Session,
    tenant_id: UUID,
    application: str,
    mark: str | None,
    confirmed: datetime,
    *,
    also: str | None = None,
    lock: bool = True,
) -> list[ReceivedTotal]:
    """The receipts of this application a decision can turn on: not told again
    since the restore, held, listed once or with a person's word; those that share
    an id, a number or the day with one of them; and ``also``'s. Locked in one
    order, so that two who would decide the same totals wait for each other. A
    money check only reads."""
    row = ReceivedTotal
    mine = of_application(db, tenant_id, application)
    before = row.received_at < confirmed
    if mark is not None:
        before = before & (row.mark != mark)
    turns = (
        select(row.id, row.told_id, row.total_id, row.currency, row.number, row.day)
        .where(
            *mine,
            before
            | (row.held != "")
            | row.listed.is_not(None)
            | row.counts.is_not(None)
            | (row.entry_n == 0),
        )
        .cte("turns")
    )
    wanted = [
        row.id.in_(select(turns.c.id)),
        row.told_id.in_(select(turns.c.told_id)),
        row.total_id.in_(select(turns.c.total_id)),
        tuple_(row.currency, row.number).in_(select(turns.c.currency, turns.c.number)),
        row.day.in_(select(turns.c.day)),
    ]
    if also is not None:
        wanted += [row.told_id == also, row.total_id == also]
    query = (
        select(row)
        .where(*mine, or_(*wanted))
        .order_by(row.currency, row.number, row.received_at)
    )
    if lock:
        # another save may have settled one while this one waited
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def _shares(one: ReceivedTotal, other: ReceivedTotal) -> bool:
    return bool(one.told_id and one.told_id == other.told_id) or bool(
        one.total_id and one.total_id == other.total_id
    )


def _members(row: ReceivedTotal) -> set[tuple]:
    """(owner, kind, id, part) of each document it holds."""
    said = row.message or {}
    found = {tuple(str(x) for x in one) for one in _lists(said.get("members"), 4)}
    for kind, ident in _lists([said.get("document")], 2):
        found.add((str(said.get("owner")), str(kind), str(ident), ""))
    return found


def _lists(value: object, length: int) -> list[list[Any]]:
    """Those of ``value`` that are lists of this length. A total kept for an unknown
    word may hold anything in their place, and says no document there (D-2491)."""
    held = value if isinstance(value, list) else []
    return [one for one in held if isinstance(one, list) and len(one) == length]


def _documents_of(row: ReceivedTotal) -> set[tuple]:
    """(owner, kind, id) of each document it holds, pays off or takes back."""
    said = row.message or {}
    owner = str(said.get("owner"))
    found = {member[:3] for member in _members(row)}
    found |= {
        (str(paid[1]), str(paid[2]), str(paid[3]))
        for paid in _lists(said.get("settles"), 4)
    }
    found |= {
        (owner, str(one[0]), str(one[1])) for one in _lists([said.get("undoes")], 2)
    }
    return found


def _overlaps(one: ReceivedTotal, other: ReceivedTotal) -> bool:
    """By sender and day, or by a document (the rows are one sender's)."""
    return one.day == other.day or bool(_documents_of(one) & _documents_of(other))


def _same_claim(old: ReceivedTotal, new: ReceivedTotal) -> bool:
    """One received before this was kept says no module and no rate."""
    return (old.currency, old.day) == (new.currency, new.day) and (
        old.module is None or (old.module, old.rate) == (new.module, new.rate)
    )


def _same_message(new: ReceivedTotal, old: ReceivedTotal) -> bool:
    """Everything a total said but its number and checksum: one document's own
    total made again, which amounts alone do not tell."""
    if new.message is None or old.message is None:
        return False
    left_out = (*NOT_CONTENT, "number", "takes_back")  # takes_back: numbers too
    return {k: v for k, v in new.message.items() if k not in left_out} == {
        k: v for k, v in old.message.items() if k not in left_out
    }


def _same_amounts(new: ReceivedTotal, old: ReceivedTotal) -> bool:
    """Equal but for the documents' ids, which may be other documents."""
    return bool(
        new.amounts_fingerprint and old.amounts_fingerprint == new.amounts_fingerprint
    )


def _same_documents(new: ReceivedTotal, old: ReceivedTotal) -> bool:
    """The same documents with the same amounts and VAT, under whatever number:
    only this takes an old one's place by itself. Equal amounts of other
    documents may be another sale; one total of a day may carry the VAT of all."""
    members = _members(new)
    return (
        bool(members)
        and members == _members(old)
        and _vat_figures(new) == _vat_figures(old)
        and (_same_message(new, old) or _same_amounts(new, old))
    )


def _vat_figures(row: ReceivedTotal) -> list[list[str]]:
    figures = row.figures if isinstance(row.figures, list) else []
    return sorted(
        [str(value) for value in figure] if isinstance(figure, list) else [str(figure)]
        for figure in figures
    )


def _connected(db: Session, tenant_id: UUID, application: str) -> set[UUID]:
    """The connections the daily totals of this application still come by."""
    return connections_of(db, tenant_id, _FLOW) & (
        connections_of_application(db, tenant_id, application)
    )


def _read_to_end(
    db: Session, tenant_id: UUID, application: str, confirmed: datetime
) -> bool:
    needed = _connected(db, tenant_id, application)
    read = read_connections(db, tenant_id, _FLOW, confirmed, to_the_end=True)
    return bool(needed) and needed <= read


def not_read_since_restore(
    db: Session, tenant_id: UUID, first: date, last: date
) -> str:
    """Until a restored sender's lists are read to the end, its old numbers
    fill the gap check and the highest number. With no connection left nothing
    reads them, and that is not "read". Where a person retired it for good, a period
    that begins after its last figure and after that day is free (D-2362). A figure of
    before the restore no longer says up to which day a connection that reads is
    complete: what was lost may be entered again (D-2423)."""
    for application in _applications(db, tenant_id):
        mark, confirmed = present_mark(db, tenant_id, application)
        if confirmed is None:
            continue
        needed = connections_of(db, tenant_id, _FLOW) & (
            connections_of_application(db, tenant_id, application)
        )
        if not needed:
            if retired_before(db, tenant_id, application, first):
                continue
            return (
                "the sending application was restored from a backup and no "
                "connection reads its daily totals any more: VAT may be missing"
            )
        if needed - read_connections(db, tenant_id, _FLOW, confirmed, to_the_end=True):
            return (
                "the sending application was restored from a backup and its daily "
                "totals have not all been read since: VAT may be missing"
            )
        figure = ControlFigureReceived
        said = {
            one.sender
            for one in db.execute(
                select(figure.sender, figure.mark, figure.received_at).where(
                    figure.tenant_id == tenant_id,
                    figure.sender.in_({str(one) for one in needed}),
                )
            ).all()
            if not received_before(one, mark, confirmed)
        }
        if {str(one) for one in needed} - said:
            return (
                "the sending application was restored from a backup and has not said "
                "since, by a control figure, up to which day it is complete: VAT may "
                "be missing"
            )
    return ""


def _number_reused(
    row: ReceivedTotal,
    rows: list[ReceivedTotal],
    mark: str | None,
    confirmed: datetime,
) -> bool:
    return any(
        other.currency == row.currency
        and other.number == row.number
        and _ident(other) != _ident(row)
        and not received_before(other, mark, confirmed)
        for other in rows
    )


@dataclass
class View:
    """One restored sender as it is now: what counts and what stands of each
    total, worked out afresh."""

    db: Session
    tenant_id: UUID
    application: str
    mark: str | None
    confirmed: datetime
    rows: list[ReceivedTotal]
    #: Every list of the sender has been read to its end since the restore.
    read: bool
    _stands: dict[UUID, tuple[JournalEntry | None, list]] = field(default_factory=dict)
    _same: dict[UUID, list[ReceivedTotal]] = field(default_factory=dict)
    _touch: dict[UUID, set[tuple]] = field(default_factory=dict)
    _unread: dict[UUID, str] = field(default_factory=dict)

    def forget(self) -> None:
        """Something was changed: what was worked out is worked out again."""
        self._stands.clear()
        self._same.clear()

    def same(self, row: ReceivedTotal) -> list[ReceivedTotal]:
        """Every receipt of the total ``row`` is one of."""
        if not self._same:  # one pass, for there may be thousands
            by: dict[tuple[str, str], list[ReceivedTotal]] = {}
            for one in self.rows:
                for name in ("told_id", "total_id"):
                    if said := getattr(one, name):
                        by.setdefault((name, said), []).append(one)
            for one in self.rows:
                wanted = {one.id} | {
                    other.id
                    for name in ("told_id", "total_id")
                    for other in by.get((name, getattr(one, name)), ())
                }
                self._same[one.id] = (
                    [one]
                    if len(wanted) == 1
                    else [other for other in self.rows if other.id in wanted]
                )
        return self._same.get(row.id) or [row]

    def told(self, row: ReceivedTotal) -> bool:
        return any(
            not received_before(one, self.mark, self.confirmed)
            for one in self.same(row)
        )

    def known(self, row: ReceivedTotal) -> bool | None:
        """Whether the sender says it: None where that is not certain yet."""
        if self.told(row):
            return True
        if self.read or _number_reused(row, self.rows, self.mark, self.confirmed):
            return False
        return None

    def counts(self, row: ReceivedTotal) -> bool | None:
        return self.known(row) if row.counts is None else row.counts

    def came_new(self, row: ReceivedTotal) -> bool:
        """First told after the restore."""
        return all(
            _aware(one.received_at) >= _aware(self.confirmed) for one in self.same(row)
        )

    def totals(self) -> list[ReceivedTotal]:
        """One receipt for each total: the first of those that share its id and
        that no other of them replaced."""
        found = []
        for row in self.rows:
            same = self.same(row)
            ids = {one.id for one in same}
            last = [one for one in same if one.replaced_by not in ids]
            if last and last[0] is row and row.replaced_by is None:
                found.append(row)
        return found

    def stands(self, row: ReceivedTotal) -> tuple[JournalEntry | None, list]:
        """(its own entry, its VAT figures in the register) as they stand."""
        if row.id not in self._stands:
            self._stands[row.id] = (
                own_entry(self.db, self.tenant_id, row),
                _vat_standing(self.db, self.tenant_id, row),
            )
        return self._stands[row.id]

    def unread(self, row: ReceivedTotal) -> str:
        """Why it can't be read; "": it can."""
        if row.id not in self._unread:  # what it says never changes
            self._unread[row.id] = unread(row)
        return self._unread[row.id]

    def stood(self, row: ReceivedTotal) -> bool:
        """Something of it stands before a press: its entry, its figures in the
        register, the note that it books nothing; or its content was not kept to
        tell by. Received, held, refused or listed is not standing."""
        return (
            row.message is None
            or any(self.stands(row))
            or _noted_as_nothing(self.db, self.tenant_id, row)
        )

    def asks(self, row: ReceivedTotal) -> str:
        """`BOOK`, `OUT`, `ASK`, or "": what stands is what counts."""
        if row.message is None:
            return ""  # its content was not kept: named, never pressed
        counts = self.counts(row)
        entry, vat = self.stands(row)
        if counts is False:
            return OUT if entry is not None or vat else ""
        if entry is not None or (vat and not _has_lines(row)):
            return ASK if counts is None else ""
        if counts is None:
            return ASK if row.held or vat else ""
        # refused in the ordinary way and never doubted: its own line has it
        doubted = row.held or row.entry_n == 0 or row.counts is not None
        if not doubted and row.listed:
            doubted = _refusal_line(self, row) is not None
        return BOOK if doubted else ""

    def _touches(self, row: ReceivedTotal) -> set[tuple]:
        """Its day and its documents, by which another total touches it."""
        if row.id not in self._touch:
            self._touch[row.id] = {("day", row.day)} | _documents_of(row)
        return self._touch[row.id]

    def groups(self) -> list[list[ReceivedTotal]]:
        """The totals, together with every one that touches them by the day or a
        document, or touches one that does: a press must see all that can turn on
        it."""
        totals = self.totals()
        of: dict[tuple, int] = {}
        root = list(range(len(totals)))

        def top(at: int) -> int:
            while root[at] != at:
                root[at] = root[root[at]]
                at = root[at]
            return at

        for at, one in enumerate(totals):
            for touched in self._touches(one):
                first = of.setdefault(touched, at)
                root[top(at)] = top(first)
        found: dict[int, list[ReceivedTotal]] = {}
        for at, one in enumerate(totals):
            found.setdefault(top(at), []).append(one)
        return list(found.values())

    def group(self, start: ReceivedTotal) -> list[ReceivedTotal]:
        return next(
            (group for group in self.groups() if any(o.id == start.id for o in group)),
            [start],
        )


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def view_of(
    db: Session,
    tenant_id: UUID,
    application: str,
    *,
    also: str | None = None,
    lock: bool = True,
) -> View | None:
    """None: no restore of it is confirmed."""
    mark, confirmed = present_mark(db, tenant_id, application)
    if confirmed is None:
        return None
    rows = _rows(db, tenant_id, application, mark, confirmed, also=also, lock=lock)
    read = _read_to_end(db, tenant_id, application, confirmed)
    return View(db, tenant_id, application, mark, confirmed, rows, read)


def _views(db: Session, tenant_id: UUID, *, lock: bool = True) -> list[View]:
    found = [
        view_of(db, tenant_id, application, lock=lock)
        for application in _applications(db, tenant_id)
    ]
    return [one for one in found if one is not None]


def arrived(
    db: Session,
    tenant_id: UUID,
    new: ReceivedTotal,
    application: str,
    mark: str,
    confirmed: datetime,
) -> None:
    """A total not seen before, after a confirmed restore of its sender."""
    also = _ident(new)
    view_of(db, tenant_id, application, also=also)
    # read again: who held the locks first may have added a receipt meanwhile
    view = view_of(db, tenant_id, application, also=also)
    if view is None:
        return
    if new not in view.rows:
        view.rows.append(new)
        view.forget()
    twins = [
        r
        for r in view.rows
        if r.id != new.id and also is not None and _ident(r) == also
    ]
    if not twins:
        _decide(view, new)
        return
    # the same total by another road: the first one books it, or nothing does
    for twin in twins:
        if twin.counts:
            _word_ends(db, tenant_id, [twin], "the sender told it again")
        if not (
            twin.held
            or twin.booked_number is not None
            or twin.entry_n == 0
            or twin.counts is not None
        ):
            continue
        new.total_id = twin.total_id
        new.booked_number = twin.booked_number or twin.number
        new.entry_n = twin.entry_n
        _copy_word(twin, new)
        new.vat_placed, new.vat_note = True, ""
        if twin.entry_n == 0 and twin.counts is None:
            twin.held = _LISTED  # taken out while it was gone: a person books it
        db.flush()
        relist(view)
        return


def _watched(view: View, new: ReceivedTotal) -> bool:
    """A day up to the restore, while nobody has said what was restored was
    compared."""
    return recovering(view.db, view.tenant_id, view.application) and (
        new.day is None
        or new.day <= company_day(view.db, view.tenant_id, view.confirmed)
    )


def _doubtful(view: View, new: ReceivedTotal) -> list[ReceivedTotal]:
    """The older totals ``new`` can't be booked beside unseen: not told again,
    and in the books or not known to be out of them; or the same foreign document
    taken out, which only a press books again."""
    said = (new.message or {}).get("document")
    found = []
    for row in view.totals():
        if row.id == new.id or view.told(row):
            continue
        if said is not None and row.entry_n == 0:
            if (row.message or {}).get("document") == said:
                found.append(row)
                continue
        if not _overlaps(new, row):
            continue
        gone = view.known(row) is False and row.counts is None
        if gone and row.message is not None and not any(view.stands(row)):
            continue
        found.append(row)
    return found


def _decide(view: View, new: ReceivedTotal) -> None:
    db = view.db
    lost = [
        r
        for r in view.totals()
        if r.id != new.id
        and _same_claim(r, new)
        and not view.told(r)
        and not r.held
        and r.entry_n != 0
        and r.counts is not False
        and _same_documents(new, r)
    ]
    if lost:  # at once: whether or not the lists are read
        _take_place(view, new, lost[0])
        _judge_again(view, lost[0])
        relist(view)
        return
    olds = _doubtful(view, new)
    worded = [
        r
        for r in view.totals()
        if r.id != new.id and r.counts is not None and _overlaps(new, r)
    ]
    twice = [
        r
        for r in view.totals()
        if r.id != new.id and view.told(r) and _members(r) & _members(new)
    ]
    if not (olds or worded or twice or _watched(view, new)):
        new.held = ""
        db.flush()
        return
    if any(view.known(r) is None for r in olds) and not view.read:
        new.held = _WAITS_TO_BE_JUDGED  # one of them may yet be told again
        db.flush()
        return
    new.held = _LISTED  # nothing books it until a person presses
    for row in view.group(new):
        # a word was given without this one: it is asked again, nothing moves
        _word_ends(
            db,
            view.tenant_id,
            view.same(row),
            f"{named(new)}, came beside it: it is asked again",
        )
    db.flush()
    relist(view)


def _judge_again(view: View, taken: ReceivedTotal) -> None:
    """A listed total that was doubted beside ``taken``, whose place an equal one
    has now taken, is judged again: it may turn out ordinary."""
    view.forget()
    for other in view.rows:
        if (
            other.held in _OPEN
            and view.told(other)
            and other.counts is None
            and other.entry_n is None
            and _overlaps(other, taken)
        ):
            withdraw(view.db, view.tenant_id, other)
            other.listed, other.held = None, _WAITS_TO_BE_JUDGED


def _unsay(row: ReceivedTotal) -> None:
    row.counts, row.counts_by, row.counts_at, row.counts_why = None, "", None, ""


def named(row: ReceivedTotal) -> str:
    """One total for the history: after a restore two can share a number."""
    return f"{row.currency} {row.number} of {row.day}, receipt {row.id}"


def _word_ends(
    db: Session, tenant_id: UUID, receipts: Iterable[ReceivedTotal], because: str
) -> None:
    """A person's word on one total ends without a person saying so; its who, when
    and why go to the history, for the receipt keeps nothing of them."""
    worded = [one for one in receipts if one.counts is not None]
    if not worded:
        return
    row = worded[0]
    person = person_asking(db)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system" if person is None else "user",
        actor_id=running_job() if person is None else person,
        action="booking.total_word_ended",
        entity_type="received_total",
        entity_id=str(row.id),
        details={
            "total": named(row),
            "counts": "yes" if row.counts else "no",
            "by": row.counts_by,
            "at": "" if row.counts_at is None else row.counts_at.isoformat(),
            "why": row.counts_why,
            "ended": because,
        },
    )
    for one in worded:
        _unsay(one)


def _copy_word(of: ReceivedTotal, to: ReceivedTotal) -> None:
    to.counts, to.counts_by = of.counts, of.counts_by
    to.counts_at, to.counts_why = of.counts_at, of.counts_why


def _take_place(view: View, new: ReceivedTotal, gone: ReceivedTotal) -> None:
    """The same documents: ``new`` is the lost one made again. Nothing is booked
    and no VAT placed; it stands under the lost one's identity."""
    new.total_id = gone.total_id
    new.booked_number = gone.booked_number or gone.number
    new.entry_n = gone.entry_n
    new.held = ""
    new.vat_placed, new.vat_note = True, ""
    gone.replaced_by = new.id
    # a word that it stays agrees with the sender now
    _word_ends(view.db, view.tenant_id, [gone], f"{named(new)}, has the same documents")
    if gone.listed:
        withdraw(view.db, view.tenant_id, gone)
    view.db.flush()


def _said(view: View, row: ReceivedTotal) -> str:
    amount = "not kept" if row.amount is None else f"{row.amount}"
    vat_said = "can't be read" if view.unread(row) else f"{vat_of(row)}"
    said = (
        f"number {row.number} of {row.day} ({amount}, VAT {vat_said}; "
        f"{len(_members(row))} documents"
    )
    if row.rate:
        said += f"; rate {row.rate}"
    said += {True: "; told now", False: "; not told again", None: "; not known"}[
        view.known(row)
    ]
    if row.counts is not None:
        said += f"; a person said {'yes' if row.counts else 'no'}: {row.counts_why}"
    entry, vat = view.stands(row)
    if entry is not None:
        said += f"; in the books as {entry.number}"
    else:
        said += "; its VAT is in the register" if vat else "; not in the books"
    return said + ")"


def _documents(members: set[tuple]) -> str:
    named = [" ".join(x for x in m[1:] if x) for m in sorted(members)]
    more = len(named) - 10
    return ", ".join(named[:10]) + (f" and {more} more" if more > 0 else "")


def _by_role(row: ReceivedTotal, known: bool) -> list[tuple[str, Decimal]]:
    """(role, debit less credit) of each line. ``known``: every total it is
    compared with kept its lines; else only the amounts can be held together."""
    if not known:
        return [("amount", row.amount or Decimal(0))]
    return [
        (
            " ".join(
                [str(line[0]).removeprefix("role:"), *(str(v) for _, v in line[4])]
            ),
            Decimal(line[1]) - Decimal(line[2]),
        )
        for line in row.message.get("lines", ())
    ]


def _difference(
    booked: list[ReceivedTotal], news: list[ReceivedTotal]
) -> list[tuple[str, Decimal]]:
    """(label, amount) of what is booked less what is taken out:
    by currency, role and the line's keys (they choose the account), also in the
    books' currency where a total says a
    rate, and the VAT."""
    known = all(r.message is not None and not unread(r) for r in (*booked, *news))
    found: list[tuple[str, Decimal]] = []
    for currency in sorted({r.currency for r in (*booked, *news)}):
        sides = [
            (sign, [r for r in side if r.currency == currency])
            for sign, side in ((-1, booked), (1, news))
        ]
        rated = any(r.rate for _, side in sides for r in side)
        own: dict[str, Decimal] = {}
        books: dict[str, Decimal] = {}
        vat = Decimal(0)
        for sign, side in sides:
            for row in side:
                rate = Decimal(row.rate) if row.rate else Decimal(1)
                for role, net in _by_role(row, known):
                    own[role] = own.get(role, Decimal(0)) + sign * net
                    books[role] = books.get(role, Decimal(0)) + sign * net * rate
                vat += sign * (Decimal(0) if unread(row) else vat_of(row))
        found += [(f"{currency} {role}", own[role]) for role in sorted(own)]
        if rated:
            found += [
                (f"{currency} {role} in the books' currency", books[role])
                for role in sorted(books)
            ]
        found.append((f"{currency} VAT", vat))
    return found


def _spelled(difference: list[tuple[str, Decimal]]) -> str:
    return "; ".join(f"{label} {amount}" for label, amount in difference)


_ROADS: Final = {
    BOOK: (
        "{one} counts and is not in the books. 'Book again' books it, with "
        "everything its group needs, in one save."
    ),
    OUT: (
        "{one} is in the books and does not count. 'Take out' takes its entry and "
        "its VAT out, with everything its group needs, in one save. Its documents "
        "may have been typed again under another day: look there first. If it has "
        "to stay, say so with 'Does it count?'."
    ),
    ASK: (
        "Whether the sender still has {one} is not known. Say it first with 'Does "
        "it count?'."
    ),
}


#: Of one that counts and that nothing can book here.
_CANT_BE_READ: Final = (
    "{one} counts and is not in the books. It can't be read here: {why}. 'Book again' "
    "books it once an update can read it. If it does not count, say so with 'Does it "
    "count?'."
)


def _reason(view: View, row: ReceivedTotal, group: list[ReceivedTotal]) -> str:
    """The words of its line: the road, every total of the group, what differs."""
    asks = {one.id: view.asks(one) for one in group}
    why = view.unread(row)
    road = _CANT_BE_READ if why and asks[row.id] == BOOK else _ROADS[asks[row.id]]
    said = "After a restore of the sender. " + road.format(
        one=f"Number {row.number} of {row.day} ({row.amount})", why=why
    )
    said += " Looked at together: " + "; ".join(_said(view, one) for one in group) + "."
    outs = [one for one in group if asks[one.id] == OUT]
    books = [one for one in group if asks[one.id] == BOOK]
    if asks[row.id] == BOOK and not why:
        lacks = without_its_sale(view, row, books, outs) or after_press.never_sold(
            sys.modules[__name__], view.db, view.tenant_id, row
        )
        said += f" {lacks}" if lacks else ""
    if outs and books:
        said += (
            f" Difference, booked less taken out: {_spelled(_difference(outs, books))}."
        )
        was = set().union(*map(_members, outs))
        now = set().union(*map(_members, books))
        if gone := was - now:
            said += f" Only in the old: {_documents(gone)}."
        if added := now - was:
            said += f" Only in the new: {_documents(added)}."
        said += "".join(
            f" Number {new.number} and number {old.number}: same amounts, other "
            "documents."
            for new in books
            for old in outs
            if _same_amounts(new, old) and _members(new) != _members(old)
        )
    elif books:
        said += (
            " No total received before the restore matches it: compare it with the "
            "sender."
        )
        said += _missing_words([r for r in view.totals() if view.known(r) is not True])
    if row.held == _STRANDED:
        said += (
            " And no connection reads the sender any more. If the connection will be "
            "switched on again, wait: this line then goes."
        )
    if row.held == _LATE:
        said += " It waited too long for the sender's lists to be read."
    if not why and not _bookable(row):
        said += f" It carries VAT only: {vat_of(row)}."
    return said


def _missing_words(missing: list[ReceivedTotal]) -> str:
    """One typed again under another day is found by no rule: the person is
    told which old ones are missing."""
    if not missing:
        return ""
    named = "; ".join(
        f"number {r.number} of {r.day} ({r.amount})" for r in missing[:10]
    )
    more = len(missing) - 10
    return f" Not told again so far: {named}" + (
        f" and {more} more." if more > 0 else "."
    )


def _document(db: Session, tenant_id: UUID, row: ReceivedTotal) -> Any:
    """(identity, why it is not taken) of the total ``row`` kept."""
    from dotmac_accounting.commands import DailyTotal
    from dotmac_accounting.totals_flow import NotRoles, entry_of_total

    said = row.message
    mapped = words(db, tenant_id) if row.tax_words is None else row.tax_words
    try:
        entry = entry_of_total(said, mapped)
    except NotRoles:
        entry = entry_of_total(said, mapped, as_sent=True)
    document = said.get("document")
    return DailyTotal(
        owner=said["owner"],
        entry=entry,
        tenant_id=tenant_id,
        number=row.booked_number or row.number,
        document=None if document is None else (str(document[0]), UUID(document[1])),
        source=row.total_id or row.sender,
    )


def unread(row: ReceivedTotal) -> str:
    """Why the content that is kept can't be read; "": it can, or none is kept. Such
    a total is kept for a word unknown here (D-2253, D-2427)."""
    from dotmac_accounting.totals_flow import not_readable

    return "" if row.message is None else not_readable(row.message)


def _has_lines(row: ReceivedTotal) -> bool:
    """It says something for the ledger, whether or not that can be read."""
    return bool((row.message or {}).get("lines"))


def _bookable(row: ReceivedTotal) -> bool:
    """An entry can be made of it: it has an identity in the ledger."""
    return _has_lines(row) and not unread(row)


def _list(db: Session, tenant_id: UUID, row: ReceivedTotal, reason: str) -> None:
    """Show it with what is not booked, for a person's press. One that carries
    VAT only, or can't be read (D-2491), has no entry: its line is kept without one."""
    if not _bookable(row):
        _list_without_entry(db, tenant_id, row, reason)
        return
    total = _document(db, tenant_id, row)
    own_ledger().not_booked(
        db,
        tenant_id=tenant_id,
        owner=total.owner,
        kind=total.document_kind,
        document_id=total.document_id,
        entry=total.entry,
        reason=reason,
        actor_id="job:accounting.offer_total_vat",
        total=total.number,
    )
    found = RefusedBooking
    row.listed = str(
        db.scalar(
            select(found.id).where(
                found.tenant_id == tenant_id,
                found.owner == total.owner,
                found.document_kind == total.document_kind,
                found.document_id == str(total.document_id),
            )
        )
    )
    db.flush()


def _list_without_entry(
    db: Session, tenant_id: UUID, row: ReceivedTotal, reason: str
) -> None:
    found = RefusedBooking
    not_read = unread(row)
    owner = str(row.message["owner"]) if not not_read else row.module or ""
    line = db.scalar(
        select(found).where(
            found.tenant_id == tenant_id,
            found.owner == owner,
            found.document_kind == "daily_total",
            found.document_id == str(row.id),
        )
    )
    if line is None:
        line = found(
            tenant_id=tenant_id,
            owner=owner,
            document_kind="daily_total",
            document_id=str(row.id),
        )
        db.add(line)
    line.day, line.currency_code = row.day, row.currency
    line.amount = (row.amount or Decimal(0)) if not_read else vat_of(row)
    line.reason = reason
    line.actor_ref = "job:accounting.offer_total_vat"
    line.refused_at, line.settled_at = datetime.now(UTC), None
    line.month_closed, line.entry = False, None
    db.flush()
    row.listed = str(line.id)
    db.flush()


def _refusal_line(view: View, row: ReceivedTotal) -> RefusedBooking | None:
    """The open line about the total: the one that lists it, or the ordinary one
    of a total that was refused or waits."""
    db, tenant_id = view.db, view.tenant_id
    if row.listed:
        found = db.get(RefusedBooking, UUID(row.listed))
        if found is not None and found.tenant_id == tenant_id and not found.settled_at:
            return found
    if (at := _known_as(db, tenant_id, row)) is None:
        return None
    owner, kind, document_id = at
    return db.scalar(
        open_refusals(tenant_id).where(
            RefusedBooking.owner == owner,
            RefusedBooking.document_kind == kind,
            RefusedBooking.document_id == document_id,
        )
    )


def withdraw(db: Session, tenant_id: UUID, row: ReceivedTotal) -> None:
    """The line about ``row`` is not true any more."""
    found = db.get(RefusedBooking, UUID(row.listed)) if row.listed else None
    if found is not None and found.tenant_id == tenant_id:
        found.settled_at = datetime.now(UTC)
    db.flush()


def _identity(db: Session, tenant_id: UUID, row: ReceivedTotal) -> tuple[str, str, str]:
    total = _document(db, tenant_id, row)
    return total.owner, total.document_kind, str(total.document_id)


def _known_as(
    db: Session, tenant_id: UUID, row: ReceivedTotal
) -> tuple[str, str, str] | None:
    """Its identity in the ledger; None: it has none, being VAT only, not kept or
    not to be read (D-2491)."""
    if not _has_lines(row):
        return None
    try:
        return _identity(db, tenant_id, row)
    except ValueError:
        return None


def own_entry(db: Session, tenant_id: UUID, row: ReceivedTotal) -> JournalEntry | None:
    """The entry that books ``row``, if one stands: "book:n" of the number the
    receipt keeps. 0: none. Empty: a receipt that noted none; its identity tells,
    and for one foreign document its content too."""
    if row.entry_n == 0 or not _has_lines(row):
        return None
    try:
        if row.entry_n is None:
            query = _its_entries(db, tenant_id, row)
        else:
            query = _entries(_document(db, tenant_id, row), tenant_id).where(
                JournalEntry.source_version == f"book:{row.entry_n}"
            )
    except ValueError:
        # kept for a word unknown here, and it can't be read: nothing books it, and
        # the close names it by itself (`control_figures.not_booked_yet`)
        return None
    return db.scalar(query.where(JournalEntry.status == JournalStatus.POSTED))


def vat_in_ledger(db: Session, tenant_id: UUID, row: ReceivedTotal) -> Decimal:
    """The VAT on sales the entry of ``row`` itself holds on the accounts set for it.
    What the message says is no proof of where it was booked (D-2478)."""
    entry = own_entry(db, tenant_id, row)
    if entry is None:
        return Decimal(0)
    owner = entry.source_owner
    accounts = accounts_of_roles(db, tenant_id, owner, day_vat._tax_roles(owner))
    held = db.scalar(
        select(func.sum(JournalLine.credit - JournalLine.debit)).where(
            JournalLine.tenant_id == tenant_id,
            JournalLine.journal_id == entry.id,
            JournalLine.account_id.in_(accounts),
        )
    )
    return Decimal(0) if held is None else held


def _entries(total: Any, tenant_id: UUID) -> Any:
    return select(JournalEntry).where(
        JournalEntry.tenant_id == tenant_id,
        JournalEntry.source_owner == total.owner,
        JournalEntry.source_document_kind == total.document_kind,
        JournalEntry.source_document_id == str(total.document_id),
    )


def _its_entries(db: Session, tenant_id: UUID, row: ReceivedTotal) -> Any:
    """By its identity, and for one foreign document its content too."""
    total = _document(db, tenant_id, row)
    query = _entries(total, tenant_id).where(
        JournalEntry.source_version.like(BOOKED_LIKE)
    )
    if total.document is not None:
        said = ledger.content_of(total.entry)
        query = query.where(JournalEntry.source_fingerprint == said)
    return query


def ever_booked(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    """An entry of its own was posted once, also one reversed since."""
    if _known_as(db, tenant_id, row) is None:
        return False
    posted = (JournalStatus.POSTED, JournalStatus.REVERSED)
    query = _its_entries(db, tenant_id, row).where(JournalEntry.status.in_(posted))
    return db.scalar(query.limit(1)) is not None


def ever_in_register(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    register = tax_register()
    if register is None:
        return False
    return register.standing(db, tenant_id, register_name(row))[1] > 0


def _vat_standing(db: Session, tenant_id: UUID, row: ReceivedTotal) -> list:
    """The figures of its VAT that stand in the register; none without one."""
    if not row.figures:
        return []
    register = tax_register()
    if register is None:
        return []
    figures, put, taken = register.standing(db, tenant_id, register_name(row))
    return figures if put > taken else []


def receipts_of(db: Session, tenant_id: UUID, value: Any) -> list[UUID]:
    """The receipts whose own total ``value`` is: locked by the command that
    books it, which notes the n of its entry on them."""
    found = select(ReceivedTotal).where(
        ReceivedTotal.tenant_id == tenant_id,
        ReceivedTotal.day == value.entry.day,
        ReceivedTotal.currency == value.entry.currency,
    )
    wanted = (value.owner, value.document_kind, value.document_id)
    said = ledger.content_of(value.entry)
    mine: list[UUID] = []
    for row in db.scalars(found):
        if row.message is None or not _bookable(row) or row.replaced_by is not None:
            continue
        try:
            total = _document(db, tenant_id, row)
        except (KeyError, ValueError):
            continue  # one that can't be read stops no other booking
        if (total.owner, total.document_kind, total.document_id) == wanted:
            if ledger.content_of(total.entry) == said:
                mine.append(row.id)
    return mine


#: Before any reading: a list read to its end at whatever time.
_EVER: Final = datetime(1970, 1, 1, tzinfo=UTC)


def _list_ended(
    db: Session, tenant_id: UUID, application: str | None, sender: str
) -> bool:
    """The sender's list was read to its end and nothing of it waits to be taken
    in: what these books don't have of it came before them. After a restore: read
    so since it was confirmed; for a sender never restored: at all."""
    if application:
        _, confirmed = present_mark(db, tenant_id, application)
        if confirmed is not None:
            return _read_to_end(db, tenant_id, application, confirmed)
    return UUID(sender) in read_connections(
        db, tenant_id, _FLOW, _EVER, to_the_end=True
    )


def _documents_with(said: dict[str, Any] | None, part: str) -> set[tuple[str, str]]:
    """(owner, id) of each document whose ``part`` a total holds: "book" for a
    sale, "end" for a taking back, which names the same document."""
    return {
        (str(one[0]), str(one[2]))
        for one in _lists((said or {}).get("members"), 4)
        if one[3] == part
    }


def _holds_its_sale(said: dict[str, Any], sale: ReceivedTotal) -> bool | None:
    """Whether ``said`` takes back a document of ``sale``; None: one of them does
    not say its documents."""
    if sale.message is not None and not _has_lines(sale):
        return False  # VAT only
    ends = _documents_with(said, "end")
    sold = _documents_with(sale.message, "book")
    if not ends or not (sold or _documents_with(sale.message, "end")):
        return None
    return bool(ends & sold)


def taken_back(
    db: Session, tenant_id: UUID, said: dict[str, Any], source: str
) -> list[tuple[int, ReceivedTotal | None]]:
    """(number, its receipt) of each total ``said`` takes a sale back from; None:
    it has not come and may yet. One that came before these books read the sender
    is left out: its number is below the lowest here and the list was read to its
    end. After a restore a number can be two totals': one that holds its documents
    is meant, and of several the one told on the same side of the restore as
    ``said``."""
    numbers = sorted(int(one) for one in said.get("takes_back") or ())
    row = ReceivedTotal
    own = numbers and of_source(db, tenant_id, source)
    if not own:
        return []
    mine = (
        row.tenant_id == tenant_id,
        # by whatever connection of the application it came
        (row.application == own.application)
        if own.application
        else (row.sender == own.sender),
        row.currency == said["currency"],
    )
    ended = _list_ended(db, tenant_id, own.application, own.sender)
    mark, confirmed = None, None
    if own.application:
        mark, confirmed = present_mark(db, tenant_id, own.application)

    def old(one: ReceivedTotal) -> bool:
        return confirmed is not None and received_before(one, mark, confirmed)

    lowest = db.scalar(select(func.min(row.number)).where(*mine))
    found: list[tuple[int, ReceivedTotal | None]] = []
    for number in numbers:
        held = db.scalars(
            select(row)
            .where(*mine, row.number == number)
            .order_by(row.received_at.desc())
        ).all()
        # another total under its number is not its sale
        how = [(one, _holds_its_sale(said, one)) for one in held]
        held = [one for one, holds in how if holds] or [
            one for one, holds in how if holds is None
        ]
        same_side = [one for one in held if old(one) == old(own)]
        if same_side or (held and ended):
            found.append((number, (same_side or held)[0]))
        elif not (ended and number < lowest):
            found.append((number, None))
    return found


def _in_the_books(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    """Booked, or nothing to book, or its content was not kept to tell by. One that
    can't be read is not."""
    return (
        row.message is None
        or not _has_lines(row)
        or own_entry(db, tenant_id, row) is not None
        or _books_nothing(db, tenant_id, row)
    )


def taken_from(
    db: Session, tenant_id: UUID, said: dict[str, Any], source: str
) -> tuple[int, bool] | None:
    """The number of a total ``said`` takes a sale back from and that is not in
    the books yet, and whether a person said that it doesn't count (D-2249). None:
    all are."""
    for number, held in taken_back(db, tenant_id, said, source):
        if held is not None and held.counts is False:
            return number, True
        if held is None or not _in_the_books(db, tenant_id, held):
            return number, False
    return None


def of_source(db: Session, tenant_id: UUID, source: str) -> ReceivedTotal | None:
    """The newest receipt of the total under the sender's own id."""
    row = ReceivedTotal
    return db.scalar(
        select(row)
        .where(row.tenant_id == tenant_id, row.total_id == source)
        .order_by(row.received_at.desc())
        .limit(1)
    )


def that_takes_back(
    db: Session, tenant_id: UUID, line: RefusedBooking
) -> ReceivedTotal | None:
    """The receipt of a refused ``line``, where its total takes a sale back."""
    row = ReceivedTotal
    at = (line.owner, line.document_kind, line.document_id)
    for one in db.scalars(
        select(row).where(
            row.tenant_id == tenant_id,
            row.day == line.day,
            row.currency == line.currency_code,
            row.replaced_by.is_(None),
        )
    ).all():
        said = one.message or {}
        if not (said.get("takes_back") or _documents_with(said, "end")):
            continue
        try:
            if _known_as(db, tenant_id, one) == at:
                return one
        except (KeyError, ValueError):
            continue  # one that can't be read is not the one of this line
    return None


def list_never_sold(db: Session, tenant_id: UUID, row: ReceivedTotal | None) -> None:
    """After a restore of its sender a total that takes back what no total that counts
    sells is listed at once, so that a person can say it does not count (N3b). Without
    one only the sender can put it right."""
    if row is None or not row.application or row.counts is False:
        return
    if present_mark(db, tenant_id, row.application)[1] is None:
        return
    if after_press.never_sold(sys.modules[__name__], db, tenant_id, row):
        for_a_person(db, tenant_id, row.total_id or "")


def messages_of(
    db: Session, tenant_id: UUID, line: RefusedBooking
) -> list[DailyTotalSaid]:
    """What the sender said, of the total a refused ``line`` keeps: those that make
    its entry, else every one under its identity."""
    row = ReceivedTotal
    at = (line.owner, line.document_kind, line.document_id)
    kept = ledger.content_of(entry_from(line.entry or {}))
    same: list[DailyTotalSaid] = []
    under: list[DailyTotalSaid] = []
    for one in db.scalars(
        select(row).where(
            row.tenant_id == tenant_id,
            row.day == line.day,
            row.currency == line.currency_code,
            row.replaced_by.is_(None),
        )
    ).all():
        try:
            if not _bookable(one):
                continue
            total = _document(db, tenant_id, one)
            said = read_daily_total(one.message)
        except (KeyError, ValueError):
            continue  # one that can't be read is not the one of this line
        if (total.owner, total.document_kind, str(total.document_id)) != at:
            continue
        under.append(said)
        if ledger.content_of(total.entry) == kept:
            same.append(said)
    return same or under


def sale_of_line(db: Session, tenant_id: UUID, line: RefusedBooking) -> str:
    """Why the total of a refused ``line`` is not booked again now: it takes back
    a sale that is not in the books (D-2358). "": nothing stops it. One whose sale
    a person left out is listed for a person."""
    one = that_takes_back(db, tenant_id, line)
    if one is None:
        return ""
    source = one.total_id or ""
    wanted = taken_from(db, tenant_id, one.message, source)
    if wanted is None:
        return ""
    number, left_out = wanted
    if left_out:
        for_a_person(db, tenant_id, source)
        return line.reason
    return (
        f"It takes back number {number}, which is not in the books: book that "
        "first. If that was taken out, say with 'Does it count?' on its line "
        "that it counts."
    )


def for_a_person(db: Session, tenant_id: UUID, source: str) -> None:
    """What takes back a total that a person said doesn't count is booked by
    nothing by itself: it is listed, and its press asks for both."""
    row = ReceivedTotal
    application = db.scalar(
        select(row.application)
        .where(
            row.tenant_id == tenant_id,
            row.total_id == source,
            row.application.is_not(None),
        )
        .limit(1)
    )
    view = (
        None
        if application is None
        else view_of(db, tenant_id, application, also=source)
    )
    if view is None:  # a word is given only after a restore of the application
        raise RuntimeError("a person's word without a restored sender")
    for one in view.rows:
        if one.total_id == source:
            one.held = _LISTED
    db.flush()
    relist(view)


def without_its_sale(
    view: View,
    row: ReceivedTotal,
    comes: Iterable[ReceivedTotal],
    goes: Iterable[ReceivedTotal],
) -> str:
    """Why ``row``, which takes back, can't come in by a press; "": it can. What it
    takes back is in the books and stays, or comes in the same press. It goes by the
    numbers told, to say it before anybody presses; what counts in the end is asked
    of what stands (`after_press`)."""
    db, tenant_id = view.db, view.tenant_id
    coming, going = (
        {one.id for total in side for one in view.same(total)} for side in (comes, goes)
    )
    for number, held in taken_back(
        db, tenant_id, row.message or {}, row.total_id or ""
    ):
        if held is not None and (
            held.id in coming
            or (held.id not in going and _in_the_books(db, tenant_id, held))
        ):
            continue
        return (
            f"Number {row.number} of {row.day} ({row.amount}) takes back number "
            f"{number}, which would not be in the books: book that first, or say "
            "with 'Does it count?' that both count or that neither does."
        )
    return ""


def _naming(
    db: Session, tenant_id: UUID, currency: str, numbers: set[int]
) -> list[ReceivedTotal]:
    """The receipts of any day that say they take back one of these numbers: one
    question to the database, which hands over only those."""
    row = ReceivedTotal
    named = cast(row.message["takes_back"], JSONB)
    return list(
        db.scalars(
            select(row)
            .where(
                row.tenant_id == tenant_id,
                row.currency == currency,
                row.replaced_by.is_(None),
                or_(*(named.contains([number]) for number in sorted(numbers))),
            )
            .order_by(row.number, row.received_at)
        )
    )


def left_without_its_sale(
    view: View, goes: Iterable[ReceivedTotal], comes: Iterable[ReceivedTotal]
) -> str:
    """Why the totals that go out of the books can't; "": they can. Every reversal
    that stands, of whatever day and told again or not, goes in the same press as
    the sale it takes back, or keeps it. Asked by the one plan every road makes by
    which a total goes out, for the words it gives beforehand; a sale that has moved
    to a total of another number is found by `after_press`."""
    goes, coming = list(goes), {one.id for one in comes}
    going = {one.id for total in goes for one in view.same(total)}
    for sale in goes:
        same = view.same(sale)
        numbers = {n for one in same for n in (one.number, one.booked_number) if n}
        for row in _naming(view.db, view.tenant_id, sale.currency, numbers):
            holds = _holds_its_sale(row.message or {}, sale)
            if row.id in going or holds is False or not any(view.stands(row)):
                continue
            if holds and _held_by_others(view, row, sale, going, coming):
                continue
            return (
                f"Number {row.number} of {row.day} ({row.amount}) takes back number "
                f"{sale.number} of {sale.day}, which would go while it stays: take "
                "that one out first, or say with 'Does it count?' that number "
                f"{sale.number} counts."
            )
    return ""


def _held_by_others(
    view: View,
    row: ReceivedTotal,
    sale: ReceivedTotal,
    going: set[UUID],
    coming: set[UUID],
) -> bool:
    """What ``row`` takes back of ``sale`` is still in the books after the press, by
    totals that come in with it or that stay."""
    wanted = _documents_with(row.message, "end") & _documents_with(sale.message, "book")
    for one in view.totals():
        if one.id not in going and wanted & _documents_with(one.message, "book"):
            if one.id in coming or view.stands(one)[0] is not None:
                wanted -= _documents_with(one.message, "book")
    return not wanted


def _books_nothing(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    """By the note made when it came."""
    if (at := _known_as(db, tenant_id, row)) is None:
        return False
    owner, kind, document_id = at
    noted = TotalBookingNothing
    return (
        db.scalar(
            select(noted.id).where(
                noted.tenant_id == tenant_id,
                noted.owner == owner,
                noted.document_kind == kind,
                noted.document_id == document_id,
            )
        )
        is not None
    )


def _noted_as_nothing(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    """The rules booked it as nothing and it did not go out since."""
    return row.entry_n != 0 and _books_nothing(db, tenant_id, row)


def in_ledger(db: Session, tenant_id: UUID, row: ReceivedTotal) -> bool:
    """The ledger holds what it says: by its own entry, or by the note that the
    rules book it as nothing."""
    return own_entry(db, tenant_id, row) is not None or _noted_as_nothing(
        db, tenant_id, row
    )


def held_back(db: Session, tenant_id: UUID) -> set[tuple]:
    """(owner, kind, id) of each total no job may book: not told again since a
    restore, held, or decided by a person (D-2057)."""
    return {
        at
        for view in _views(db, tenant_id)
        for one in view.totals()
        if (
            one.held or one.counts is not None or one.entry_n == 0 or not view.told(one)
        )
        and (at := _known_as(db, tenant_id, one)) is not None
    }


def all_of_line(
    db: Session, tenant_id: UUID, line: RefusedBooking, *, lock: bool = True
) -> tuple[View, list[ReceivedTotal]] | None:
    """The totals ``line`` is about, where a restore put them in doubt; None: an
    ordinary refusal. Two totals of one foreign document, at two amounts, have one
    line. A closed line still names its totals."""
    at = (line.owner, line.document_kind, line.document_id)
    for view in _views(db, tenant_id, lock=lock):
        totals = view.totals()
        found = [
            one
            for one in totals
            if any(r.listed == str(line.id) for r in view.same(one))
        ]
        doubted = {
            one.id for one in totals if one.counts is not None or not view.told(one)
        }
        beside = [
            one
            for one in totals
            if one not in found
            and (one.rate or one.id in doubted)
            and _known_as(db, tenant_id, one) == at
        ]
        if found or any(one.id in doubted for one in beside):
            return view, found + sorted(beside, key=lambda one: one.id not in doubted)
    return None


def of_line(
    db: Session, tenant_id: UUID, line: RefusedBooking, *, lock: bool = True
) -> tuple[View, ReceivedTotal] | None:
    """One of them: a press looks at its whole group."""
    found = all_of_line(db, tenant_id, line, lock=lock)
    return None if found is None else (found[0], found[1][0])


def total_name(view: View, row: ReceivedTotal) -> str:
    """How a person tells it from another one of the same line."""
    said = f"number {row.number} of {row.day}, {row.currency} {row.amount}"
    if row.rate:
        said += f" at {row.rate}"
    told = {True: "told now", False: "not told again", None: "not known"}
    return f"{said}, {told[view.known(row)]}"


def two_on_a_line(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    """(receipt, its name) of every total that shares its line with another: what
    "Does it count?" offers to choose from. Reads only."""
    found: list[tuple[str, str]] = []
    for view in _views(db, tenant_id, lock=False):
        by: dict[tuple, list[ReceivedTotal]] = {}
        for one in view.totals():
            # a summed total has an identity of its own
            if one.rate and (at := _known_as(db, tenant_id, one)) is not None:
                by.setdefault(at, []).append(one)
        found += [
            (str(one.id), total_name(view, one))
            for rows in by.values()
            if len(rows) > 1
            for one in rows
        ]
    return found


def _stood(view: View, row: ReceivedTotal) -> bool:
    """Whether it stands in the ledger or the register, or ever did."""
    if any(view.stands(row)):
        return True
    db, tenant_id = view.db, view.tenant_id
    return ever_booked(db, tenant_id, row) or (
        bool(row.figures) and ever_in_register(db, tenant_id, row)
    )


def set_aside(db: Session, tenant_id: UUID, source: str) -> str | None:
    """For the task that books a total. None: book it. "": nothing books it, or a
    person's press does. Else why a person decides."""
    row = ReceivedTotal
    application = db.scalar(
        select(row.application)
        .where(
            row.tenant_id == tenant_id,
            row.total_id == source,
            row.application.is_not(None),
        )
        .limit(1)
    )
    if application is None or present_mark(db, tenant_id, application)[1] is None:
        return None
    ledger.restored_turn(db, tenant_id)
    view = view_of(db, tenant_id, application, also=source)
    if view is None:
        return None
    for one in view.rows:
        if one.total_id != source:
            continue
        if one.held or one.entry_n == 0 or one.counts is False:
            return ""
        if one.counts is None and not view.told(one):
            return _OLD
    return None


def shared_part(view: View, group: Iterable[ReceivedTotal]) -> str:
    """Why these can't all stand: one part of a document in two that count."""
    held: dict[tuple, ReceivedTotal] = {}
    for row in group:
        if view.counts(row) is not True:
            continue
        for part in sorted(_members(row)):
            other = held.setdefault(part, row)
            if other is not row:
                return (
                    f"{_documents({part})} is in number {other.number} of {other.day} "
                    f"and in number {row.number} of {row.day}, and both would count: "
                    "say with 'Does it count?' which one does not."
                )
    return ""


def said_together(view: View, row: ReceivedTotal) -> list[ReceivedTotal]:
    """The totals one word is given for. One summed total of a day carries the
    VAT of all of that day in its currency, so a word on one is for every summed
    total of the day and currency on the same side: those not told again, or
    those that came new since the restore. One foreign document's own total has a
    rate and is said alone."""
    told = view.told(row)
    return [
        one
        for one in view.totals()
        if one.id == row.id
        or (
            not (row.rate or one.rate)
            and (one.day, one.currency) == (row.day, row.currency)
            and view.told(one) == told
            and (not told or view.came_new(one) or one.counts is not None)
        )
    ]


def say(
    view: View,
    row: ReceivedTotal,
    counts: bool,
    *,
    why: str,
    by: str,
    now: datetime,
) -> list[ReceivedTotal]:
    """A person's word whether a total counts. Nothing is posted: where what
    stands is not what counts now, it is listed for the press."""
    if counts:
        # "yes" keeps what stood. One that never did is only told by the sender
        never = [
            one
            for one in said_together(view, row)
            if view.known(one) is not True and not _stood(view, one)
        ]
        if row in never:
            raise ConflictError(
                f"{total_name(view, row).capitalize()}, never stood in the books or "
                "in the VAT register, so there is nothing to keep. If it is a sale, "
                "the sender has to say it.",
                code="blocked",
            )
    else:
        never = []
    said = [one for one in said_together(view, row) if one not in never]
    for total in said:
        agrees = view.known(total) is counts
        for one in view.same(total):
            if agrees:
                _unsay(one)
            else:
                one.counts, one.counts_by = counts, by[:255]
                one.counts_at, one.counts_why = now, why[:500]
    group = view.group(row)
    if refused := shared_part(view, group) or day_vat.split(view, group, said=True):
        raise ConflictError(refused, code="blocked")
    view.db.flush()
    relist(view)
    return said


def back(db: Session, tenant_id: UUID, row: ReceivedTotal) -> None:
    """The sender still has it: its receipt has just moved to the new mark. A word
    that it counts ends, for the sender says so too. One taken out while it was
    gone is listed, for a person's press."""
    if row.counts is None and row.entry_n != 0 and not (row.listed or row.held):
        return  # never in doubt: thousands of these come after a restore
    ends = [row] if row.counts else []
    view = None
    if row.application is not None:
        view = view_of(db, tenant_id, row.application, also=_ident(row))
    if view is not None:
        ends += [one for one in view.same(row) if one.counts and one is not row]
    _word_ends(db, tenant_id, ends, "the sender told it again")
    if view is None:
        return
    if row.entry_n == 0 and row.counts is None and row.message is not None:
        row.held = _LISTED
    db.flush()
    relist(view)


def _wait_days(db: Session, tenant_id: UUID) -> int:
    scope = SettingScope.tenant(tenant_id)
    return int(resolve_strict(db, WAIT_DAYS, scope=scope))


def _waited(row: ReceivedTotal, confirmed: datetime, days: int) -> bool:
    """Counted from its arrival, or from the restore where it came before."""
    came, then = (
        one if one.tzinfo else one.replace(tzinfo=UTC)
        for one in (row.received_at, confirmed)
    )
    return datetime.now(UTC) - max(came, then) >= timedelta(days=days)


def _close(view: View, row: ReceivedTotal) -> None:
    """What stands of it is what counts: its line goes. One that doesn't count
    and never stood is out, so nothing books it later by itself."""
    db = view.db
    counts = view.counts(row)
    if counts is False or row.listed:
        line = _refusal_line(view, row)
        # an ordinary refusal of a total that counts stays
        if line is not None and (counts is False or str(line.id) == row.listed):
            line.settled_at = datetime.now(UTC)
    if counts is False:
        for one in view.same(row):
            one.entry_n, one.held = 0, ""
            one.vat_placed, one.vat_note = True, ""
    elif counts and row.held in _OPEN:
        row.held = ""
    db.flush()


def _read_since(view: View, row: ReceivedTotal, line: RefusedBooking) -> bool:
    """It was listed while it could not be read, and an update reads it now: it gets
    the line it would have had (D-2491)."""
    if line.entry is not None or view.unread(row):
        return False
    return _has_lines(row) or line.amount != vat_of(row)


def _urgent(view: View, row: ReceivedTotal) -> bool:
    if row.held or row.listed or row.counts is not None:
        return True
    if view.told(row):
        return row.entry_n == 0
    return view.read


def relist(view: View) -> None:
    """Every line says what is true now: a total that asks something of a person
    is listed with its group, any other's line is closed. Posts nothing."""
    view.forget()
    for group in view.groups():
        # nothing of it is in doubt, or only until the sender's lists are read
        if not any(_urgent(view, one) for one in group):
            continue
        # one still waits for the sender's lists: judged with it, later
        if any(one.held == _WAITS_TO_BE_JUDGED for one in group):
            continue
        asks = {one.id: view.asks(one) for one in group}
        #: one whose sender is only not read yet is asked about beside another
        pressing = any(one.held in _OPEN for one in group) or any(
            how in (BOOK, OUT) for how in asks.values()
        )
        kept = [one for one in group if one.message is not None]
        asking = [
            one
            for one in kept
            if asks[one.id] in (BOOK, OUT) or (asks[one.id] == ASK and pressing)
        ]
        # closed before listed: two totals of one foreign document share a line,
        # which stays open while one of them asks something
        for one in kept:
            if one not in asking:
                _close(view, one)
        for one in asking:
            said = _reason(view, one, group)
            line = _refusal_line(view, one)
            if line is not None and one.listed and _read_since(view, one, line):
                withdraw(view.db, view.tenant_id, one)
                line = None
            if line is None or not one.listed:
                _list(view.db, view.tenant_id, one, said)
            elif line.reason != said:
                line.reason = said
    view.db.flush()


def judge(db: Session, tenant_id: UUID) -> list[ReceivedTotal]:
    """Judge again what waits, then list what a person has to put right. Returns
    those that turned out ordinary: they are to be booked."""
    released: list[ReceivedTotal] = []
    for view in _views(db, tenant_id):
        released += _judge_sender(view)
    return released


def _judge_sender(view: View) -> list[ReceivedTotal]:
    db, tenant_id = view.db, view.tenant_id
    released: list[ReceivedTotal] = []
    if not _connected(db, tenant_id, view.application):
        # no list will ever say which took whose place (D-2011): each is listed
        for one in view.rows:
            if one.held in (_WAITS_TO_BE_JUDGED, _LATE):
                one.held = _STRANDED
        relist(view)
        return released
    again = (_STRANDED, _LATE) if view.read else (_STRANDED,)
    view.forget()
    for one in view.rows:
        if one.held in again:  # listed for want of a connection, or of lists
            withdraw(db, tenant_id, one)
            one.listed, one.held = None, _WAITS_TO_BE_JUDGED
    db.flush()
    for one in list(view.rows):
        if one.held != _WAITS_TO_BE_JUDGED:
            continue
        if not view.told(one):  # kept before this restore: the rule says the rest
            one.held = _LISTED if view.read else one.held
            continue
        _decide(view, one)
        if not one.held and one.booked_number is None and one.entry_n is None:
            released.append(one)
    waiting = [one for one in view.rows if one.held == _WAITS_TO_BE_JUDGED]
    if waiting:
        days = _wait_days(db, tenant_id)
        for one in waiting:
            if _waited(one, view.confirmed, days):
                one.held = _LATE
    db.flush()
    relist(view)
    return released


_AT_THE_CLOSE: Final = {
    BOOK: "{one} counts and is not in the books: press 'Book again' on its line",
    OUT: (
        "{one} is in the books and does not count: press 'Take out' on its line, or "
        "say with 'Does it count?' that it stays"
    ),
    ASK: (
        "{one}: whether the sender still has it is not known until its lists are read"
    ),
}


def at_the_close(db: Session, tenant_id: UUID, last: date) -> dict[UUID, str]:
    """By receipt, what a month that ends on ``last`` says of the totals of its
    restored senders: the line of one that asks something, once however many
    connections it came by; "" for one of which nothing is to be booked, because it
    does not count, or went out before and nothing was told since. A closed month
    keeps what it holds, so what does not count is named too."""
    found: dict[UUID, str] = {}
    for view in _views(db, tenant_id, lock=False):
        for row in view.totals():
            if row.day is not None and row.day > last:
                continue
            counts, how = view.counts(row), view.asks(row)
            if not how and counts is not False and (counts or row.entry_n != 0):
                continue  # the ordinary way
            said = ""
            if how:
                owner = str((row.message or {}).get("owner") or row.module or "")
                amount = "" if row.amount is None else f" ({row.amount:,.2f})"
                one = f"total {owner} {row.currency} #{row.number} of {row.day}{amount}"
                said = _AT_THE_CLOSE[how].format(one=one)
                if how == BOOK and (why := view.unread(row)):
                    said = f"{one} counts and can't be read here: {why}"
                if how == ASK and row.listed:  # else there is no button yet
                    said += ", or a person says it with 'Does it count?' on its line"
                if row.held == _WAITS_TO_BE_JUDGED:
                    said = f"{one} waits until the sender's lists are read"
            for same in view.same(row):
                found[same.id] = said if same is row else ""
    return found


def lost_without_content(
    db: Session, tenant_id: UUID
) -> list[tuple[str, date | None, Decimal | None]]:
    """(words, day, amount) of each total after a restore that can be named and
    not listed with a button: one received before its content was kept."""
    return [
        (
            f"total {r.currency} #{r.number} of {r.day} is booked here and "
            "gone at the sender",
            r.day,
            r.amount,
        )
        for view in _views(db, tenant_id, lock=False)
        if view.read
        for r in view.totals()
        if r.message is None and not view.told(r)
    ]


def words_against(
    db: Session, tenant_id: UUID
) -> list[tuple[str, date | None, Decimal | None]]:
    """(words, day, amount) of each total a person's word sets against its sender,
    until the word ends."""
    row = ReceivedTotal
    named = db.scalars(
        select(row)
        .where(row.tenant_id == tenant_id, row.counts.is_not(None))
        .order_by(row.day, row.currency, row.number)
    ).all()
    found, seen = [], set()
    for one in named:
        if (_ident(one) or one.id) in seen or one.replaced_by is not None:
            continue
        seen.add(_ident(one) or one.id)
        said = "counts" if one.counts else "does not count"
        at = "" if one.counts_at is None else f" on {_aware(one.counts_at):%Y-%m-%d}"

        found.append(
            (
                f"total {one.currency} #{one.number} of {one.day} {said}: said by "
                f"{one.counts_by}{at}, {one.counts_why}",
                one.day,
                one.amount,
            )
        )
    return found


__all__ = [
    "ASK",
    "BOOK",
    "OUT",
    "WAIT_DAYS",
    "View",
    "all_of_line",
    "arrived",
    "at_the_close",
    "back",
    "for_a_person",
    "held_back",
    "in_ledger",
    "left_without_its_sale",
    "list_never_sold",
    "judge",
    "named",
    "lost_without_content",
    "not_read_since_restore",
    "of_application",
    "of_line",
    "of_source",
    "own_entry",
    "receipts_of",
    "relist",
    "said_together",
    "sale_of_line",
    "say",
    "set_aside",
    "shared_part",
    "taken_back",
    "taken_from",
    "that_takes_back",
    "total_name",
    "two_on_a_line",
    "withdraw",
    "without_its_sale",
    "words_against",
]
