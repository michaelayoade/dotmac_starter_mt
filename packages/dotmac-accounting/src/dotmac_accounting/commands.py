"""Journals and months, on the money command road.

A journal's and a month's status change by their declared actions only; a
person's button, a job and another program go by these commands. What a
document books goes through `ledger.AccountingLedger` inside the document's own
command.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any, ClassVar
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import person_asking, running_job
from dotmac_kernel.booking import (
    Entry,
    LedgerRefusal,
    bound_ledger,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import (
    Answer,
    Command,
    Effect,
    Key,
    Locked,
    Move,
    run_command,
    run_together,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.record_actions import Act, Step, actions_of
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_accounting import closing as _closing  # noqa: F401 - wires its steps
from dotmac_accounting import month_approval, month_end, notices, service
from dotmac_accounting.contracts import (
    AccountingError,
    CloseCheck,
    CreateJournal,
    JournalStatus,
    PeriodCloseEvidence,
    PeriodStatus,
    ReverseJournal,
    VoidDraftJournal,
)
from dotmac_accounting.ledger import (
    before_the_books,
    book_total_again,
    booked_turn,
    content_of,
    entries_of,
    first_open_after,
    opened_mark,
    own_ledger,
    redo_difference,
    staff_asking,
    take_out_total,
)
from dotmac_accounting.manifest import PERIOD_CLOSED, module
from dotmac_accounting.models import (
    AccountingDimensionValue,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    MonthCheckAsked,
    MonthLeftOpen,
    OpeningUse,
    PeriodEvent,
    PostedLedgerDimension,
    PostedLedgerLine,
    ReceivedTotal,
    RefusedBooking,
    TotalBookingNothing,
    UnsettledPayment,
)
from dotmac_accounting.posting_settings import (
    CLOSED_PERIOD_POLICY,
    HOLD,
    VOID_SECOND_PERSON,
)
from dotmac_accounting.roles import with_accounts
from dotmac_accounting.used_accounts import booked_entry, note_made_from_kept

MAKE_JOURNAL = "accounting.journal.make"
_POSTING = (
    JournalLine,
    JournalLineDimension,
    PostedLedgerLine,
    PostedLedgerDimension,
    FiscalPeriod,
    # a booking opens its month where the night job has not (`_open_if_due`)
    PeriodEvent,
)
#: What booking a document writes. The first line of a record a dimension follows
#: adds its value. Of a foreign payment the ledger also keeps that it took the
#: opening balance's rate, or that it names nothing it pays off.
_BOOKING = (
    JournalEntry,
    *_POSTING,
    RefusedBooking,
    ReceivedTotal,
    AccountingDimensionValue,
    OpeningUse,
    UnsettledPayment,
)


@contextmanager
def _refusals():
    try:
        yield
    except AccountingError as exc:
        raise ConflictError(str(exc), code="blocked") from exc


def _db(record: Any) -> Session:
    db = object_session(record)
    assert db is not None
    return db


def _scope(locked: Locked) -> TenantScope:
    return TenantScope(locked.tenant_id)


def _journal_row(db: Session, tenant_id: UUID, journal_id: UUID) -> JournalEntry:
    row = db.scalar(
        select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id, JournalEntry.id == journal_id
        )
    )
    if row is None:
        raise NotFoundError("The journal is not there.")
    return row


def _period_on(db: Session, tenant_id: UUID, day: date) -> UUID:
    with _refusals():
        return service._period_for_date(db, tenant_id, day).id


# ── Making a journal by hand ─────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MakeJournal:
    journal: CreateJournal


def _source(value: MakeJournal) -> Mapping[str, Any]:
    source = value.journal.source.normalized()
    return {
        "source_owner": source.owner,
        "source_document_kind": source.document_kind,
        "source_document_id": source.document_id,
        "source_version": source.version,
    }


def _make(locked: Locked, value: MakeJournal, now: datetime) -> Sequence[Any]:
    period = locked.all(FiscalPeriod)[0]
    command = replace(value.journal, made_by=locked.actor_id)
    source = command.source.normalized()
    with _refusals():
        row = service.create_journal(
            _db(period),
            scope=_scope(locked),
            command=command,
            idempotency_key=f"make:{source.owner}:{source.document_id}:{source.version}",
            idempotency_expires_at=None,
            recorded_at=now,
        )
    return (row,)


MAKE = Command(
    name=MAKE_JOURNAL,
    module=module,
    permission="accounting.journal.change",
    action=MAKE_JOURNAL,
    record=JournalEntry,
    find=lambda db, tenant_id, value: {
        FiscalPeriod: [_period_on(db, tenant_id, value.journal.posting_date)]
    },
    rule=_make,
    writes=(JournalEntry, JournalLine, JournalLineDimension),
    stamp=lambda row: (row.made_by, row.created_at),
    effect=Effect(
        constraint="uq_journal_entries_source_identity",
        identity=_source,
        content=lambda value: {
            "request_fingerprint": fingerprint_of(value.journal.fingerprint_payload())
        },
        live=tuple(status.value for status in JournalStatus),
    ),
)


def make_journal(ctx: ListContext, journal: CreateJournal, *, key: Key) -> Answer:
    return run_command(ctx, MAKE, MakeJournal(journal), key)


# ── Another application's daily total ──────────────────────────────────────────

BOOK_TOTAL = "accounting.total.book"
_TOTAL_KIND = "daily_total"


@dataclass(frozen=True, slots=True)
class DailyTotal:
    """What another application booked in one day, by role: one message.

    A document that comes in after its day's total went is in a further total
    for that day, under the next number. The first one is never changed."""

    #: Whose role catalogue and posting rules name the accounts.
    owner: str
    entry: Entry
    tenant_id: UUID
    #: The sender's own count of its totals.
    number: int
    #: (kind, id) when this is one foreign document by itself: it is booked
    #: under that identity, so that what later pays it off finds it.
    document: tuple[str, UUID] | None = None
    #: The sender's own id of the total: two senders count their totals each
    #: for itself (D-609), and one connected twice sends the same one (D-839).
    source: str = ""
    #: The n of "book:n". No field, so that a request says what it always said;
    #: above 1 only in the command after a restore.
    entry_n: ClassVar[int] = 1

    def __post_init__(self) -> None:
        if self.number < 1:
            raise BadRequestError("A total has a number above zero.")

    @property
    def document_kind(self) -> str:
        return _TOTAL_KIND if self.document is None else self.document[0]

    @property
    def document_id(self) -> UUID:
        if self.document is not None:
            return self.document[1]
        rate = self.entry.rate
        said = "" if rate is None else format(rate.normalize(), "f")
        return uuid5(
            self.tenant_id,
            f"{self.owner}:{self.entry.day.isoformat()}:{self.entry.currency}"
            f":{said}:{self.number}" + (f":{self.source}" if self.source else ""),
        )


def _total_identity(value: DailyTotal) -> Mapping[str, Any]:
    return {
        "source_owner": value.owner,
        "source_document_kind": value.document_kind,
        "source_document_id": str(value.document_id),
        "source_version": f"book:{value.entry_n}",
    }


def _posting_day(db: Session, tenant_id: UUID, day: date, sale: bool = False) -> date:
    """The day a total is posted: its own, unless its month is locked, or closed
    or opened again and the company books such totals in the first open month.
    A member of staff keeps the day of an opened month. ``sale``: a total that
    holds a sale posts as a sale does, whatever that setting says."""
    if sale:
        return own_ledger().posts_on(db, tenant_id, day)
    month = db.scalar(
        select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.start_date <= day,
            FiscalPeriod.end_date >= day,
            FiscalPeriod.is_adjustment.is_(False),
        )
    )
    if month is None or month.status not in (
        PeriodStatus.SOFT_CLOSED,
        PeriodStatus.REOPENED,
        PeriodStatus.LOCKED,
    ):
        return day
    if month.status is PeriodStatus.REOPENED and staff_asking(db):
        return day
    policy = resolve_strict(
        db, CLOSED_PERIOD_POLICY, scope=SettingScope.tenant(tenant_id)
    )
    if month.status is not PeriodStatus.LOCKED and policy == HOLD:
        return day
    return first_open_after(db, tenant_id, day) or day


def _total_months(db: Session, tenant_id: UUID, value: DailyTotal) -> Mapping:
    entry = value.entry
    days = {
        entry.day,
        _posting_day(db, tenant_id, entry.day, entry.may_post_later),
    }
    return {FiscalPeriod: [_period_on(db, tenant_id, day) for day in days]}


def _refusals_of(db: Session, tenant_id: UUID, value: Any) -> list[UUID]:
    """What was refused of the document earlier: booking or reversing settles it."""
    return list(
        db.scalars(
            service.open_refusals(tenant_id)
            .where(
                RefusedBooking.owner == value.owner,
                RefusedBooking.document_kind == value.document_kind,
                RefusedBooking.document_id == str(value.document_id),
            )
            .with_only_columns(RefusedBooking.id)
        )
    )


def _total_targets(db: Session, tenant_id: UUID, value: DailyTotal) -> Mapping:
    return {
        **_total_months(db, tenant_id, value),
        ReceivedTotal: _receipts_of(db, tenant_id, value),
        RefusedBooking: _refusals_of(db, tenant_id, value),
    }


#: The receipts whose own total a value is. Filled where totals come in.
RECEIPTS: list[Callable[[Session, UUID, Any], list[UUID]]] = []


def _receipts_of(db: Session, tenant_id: UUID, value: Any) -> list[UUID]:
    return [one for asked in RECEIPTS for one in asked(db, tenant_id, value)]


def _ledger_book(db: Session, tenant_id: UUID, value: Any, **more: Any) -> str:
    """Books ``value``'s document as "book:1", never a later one."""
    if value.entry_n != 1:
        raise ConflictError(
            "Only the press after a restore books a document again.", code="blocked"
        )
    return bound_ledger().book(
        db,
        tenant_id=tenant_id,
        owner=value.owner,
        kind=value.document_kind,
        document_id=value.document_id,
        entry=value.entry,
        **more,
    )


def _note_receipts(locked: Locked, entry: JournalEntry) -> None:
    """Each locked receipt of this total keeps the n of its entry."""
    for receipt in locked.all(ReceivedTotal):
        receipt.entry_n = booked_turn(entry)


def _book_total(locked: Locked, value: DailyTotal, now: datetime) -> Sequence[Any]:
    db = _db(locked.all(FiscalPeriod)[0])
    number = _ledger_book(
        db,
        locked.tenant_id,
        value,
        actor_id=locked.actor_id,
        posting_day=_posting_day(
            db, locked.tenant_id, value.entry.day, value.entry.may_post_later
        ),
    )
    row = db.scalar(
        select(JournalEntry).where(
            JournalEntry.tenant_id == locked.tenant_id, JournalEntry.number == number
        )
    )
    if row is None:
        raise ConflictError("There is nothing to book.", code="blocked")
    _note_receipts(locked, row)
    return (row,)


TOTAL = Command(
    name=BOOK_TOTAL,
    module=module,
    permission="accounting.total.book",
    action=BOOK_TOTAL,
    record=JournalEntry,
    find=_total_targets,
    rule=_book_total,
    writes=_BOOKING,
    stamp=lambda row: (row.posted_by, row.posted_at),
    effect=Effect(
        constraint="uq_journal_entries_source_identity",
        identity=_total_identity,
        content=lambda value: {"source_fingerprint": content_of(value.entry)},
        live=tuple(status.value for status in JournalStatus),
    ),
)


def books_nothing(db: Session, tenant_id: UUID, value: Any) -> bool:
    """The posting rules put each of its lines back where it came from (tax due
    at once, moved onto itself): there is no entry to make."""
    try:
        return not with_accounts(
            db,
            tenant_id,
            value.owner,
            getattr(bound_ledger(), "catalogues", None),
            value.entry.lines,
        )
    except LedgerRefusal:
        return False  # no account set: the refusal road says so


def _noted_as_nothing(ctx: ListContext, total: DailyTotal) -> bool:
    """Such a total is received and noted, once, and is no error."""
    if not books_nothing(ctx.db, total.tenant_id, total):
        return False
    try:
        # books nothing; what was refused earlier and waits is settled by it
        own_ledger().book(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=total.owner,
            kind=total.document_kind,
            document_id=total.document_id,
            entry=total.entry,
            actor_id=ctx.actor_id,
        )
    except LedgerRefusal:
        return False
    row = TotalBookingNothing
    held = ctx.db.scalar(
        select(row.id).where(
            row.tenant_id == ctx.tenant_id,
            row.owner == total.owner,
            row.document_kind == total.document_kind,
            row.document_id == str(total.document_id),
        )
    )
    if held is None:
        ctx.db.add(
            row(
                tenant_id=ctx.tenant_id,
                owner=total.owner,
                document_kind=total.document_kind,
                document_id=str(total.document_id),
                number=total.number,
                day=total.entry.day,
                currency_code=total.entry.currency,
            )
        )
        ctx.db.flush()
    return True


def _booked_before(ctx: ListContext, total: DailyTotal) -> bool:
    """Booked under the identity that left the sender out: never booked again.
    Other content under it is another sender's total and is booked."""
    if not total.source or total.document is not None:
        return False
    old = replace(total, source="")
    return (
        ctx.db.scalar(
            select(JournalEntry.id)
            .where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.source_owner == old.owner,
                JournalEntry.source_document_kind == old.document_kind,
                JournalEntry.source_document_id == str(old.document_id),
                JournalEntry.source_fingerprint == content_of(old.entry),
            )
            .limit(1)
        )
        is not None
    )


def book_daily_total(ctx: ListContext, total: DailyTotal, *, key: Key) -> Answer | None:
    """Book one day's total, once. None: there is nothing to book by the rules,
    noted as such; or it was refused, and is kept with what is not booked, so
    that it shows and may be sent again once the month is reopened."""
    if _booked_before(ctx, total):
        return None
    if _noted_as_nothing(ctx, total):
        return None
    try:
        return run_command(ctx, TOTAL, total, key)
    except LedgerRefusal as refusal:
        own_ledger().not_booked(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=total.owner,
            kind=total.document_kind,
            document_id=total.document_id,
            entry=total.entry,
            reason=str(refusal),
            actor_id=ctx.actor_id,
            total=total.number,
        )
        return None


# ── What was kept before there was accounting ──────────────────────────────────

BOOK_KEPT = "accounting.kept.book"
REVERSE_KEPT = "accounting.kept.reverse"


@dataclass(frozen=True, slots=True)
class KeptBooking:
    owner: str
    document_kind: str
    document_id: UUID
    entry: Entry
    #: Where the entry's own day takes no entries any more.
    posting_day: date | None = None
    #: The same press reverses it, on this day: what that needs is locked with it.
    back_on: date | None = None
    #: As of ``DailyTotal``.
    entry_n: ClassVar[int] = 1
    at_default_left_out: ClassVar[tuple[str, ...]] = ("back_on",)


@dataclass(frozen=True, slots=True)
class KeptReversal:
    """``record_id``: an entry of the document that stands in the books."""

    record_id: UUID
    owner: str
    document_kind: str
    document_id: UUID
    day: date
    reason: str


def _kept_targets(db: Session, tenant_id: UUID, value: KeptBooking) -> Mapping:
    days = {value.entry.day, value.posting_day or value.entry.day}
    months = [_period_on(db, tenant_id, day) for day in days]
    if value.back_on is not None:
        months += _months_since(db, tenant_id, value.entry.day)
    return {
        ReceivedTotal: _receipts_of(db, tenant_id, value),
        FiscalPeriod: months,
        RefusedBooking: _refusals_of(db, tenant_id, value),
    }


def _book_kept(locked: Locked, value: KeptBooking, now: datetime) -> Sequence[Any]:
    db = _db(locked.all(FiscalPeriod)[0])
    number = _ledger_book(
        db,
        locked.tenant_id,
        value,
        actor_id=locked.actor_id,
        posting_day=value.posting_day,
    )
    rows = tuple(
        db.scalars(
            select(JournalEntry).where(
                JournalEntry.tenant_id == locked.tenant_id,
                JournalEntry.number == number,
            )
        )
    )
    for row in rows:
        _note_receipts(locked, row)
    if value.back_on is None:
        return rows
    # all its entries with their lines: made in this save, so the reversal that
    # follows in it holds them
    made = _standing_of(db, locked.tenant_id, value)
    lines = db.scalars(
        select(JournalLine).where(
            JournalLine.tenant_id == locked.tenant_id,
            JournalLine.journal_id.in_([row.id for row in made]),
        )
    )
    return (*rows, *(row for row in made if row not in rows), *lines)


def _book_from_kept(locked: Locked, value: KeptBooking, now: datetime) -> Sequence[Any]:
    """As `_book_kept`, and says that the entry has the kept order; not of one that
    somebody booked before. One booked at this moment stops this at its insert."""
    db = _db(locked.all(FiscalPeriod)[0])
    document = (value.owner, value.document_kind, value.document_id)
    before = booked_entry(db, locked.tenant_id, *document)
    rows = _book_kept(locked, value, now)
    if before is None:
        note_made_from_kept(db, locked.tenant_id, document)
    return rows


KEPT = Command(
    name=BOOK_KEPT,
    module=module,
    permission="accounting.settings.manage",
    action=BOOK_KEPT,
    record=JournalEntry,
    find=_kept_targets,
    rule=_book_from_kept,
    writes=_BOOKING,
    stamp=lambda row: (row.posted_by, row.posted_at),
    effect=Effect(
        constraint="uq_journal_entries_source_identity",
        identity=_total_identity,
        content=lambda value: {"source_fingerprint": content_of(value.entry)},
        live=tuple(status.value for status in JournalStatus),
    ),
)


# ── Booking again what was refused ──────────────────────────────────────────

#: By a person's "Book again", and by the job of that name. One rule, the
#: identity of the first try: booked once, whoever gets there first.
BOOK_AGAIN = "accounting.booking.book_again"
BOOK_AGAIN_BY_ITSELF = "accounting.booking.book_again_by_itself"


def _again(name: str, permission: str, **only: bool) -> Command:
    return Command(
        name=name,
        module=module,
        permission=permission,
        action=name,
        record=JournalEntry,
        find=_kept_targets,
        rule=_book_kept,
        writes=_BOOKING,
        stamp=lambda row: (row.posted_by, row.posted_at),
        effect=Effect(
            constraint="uq_journal_entries_source_identity",
            identity=_total_identity,
            content=lambda value: {"source_fingerprint": content_of(value.entry)},
            live=tuple(status.value for status in JournalStatus),
        ),
        **only,
    )


AGAIN = _again(BOOK_AGAIN, "accounting.journal.post", person_only=True)
AGAIN_BY_ITSELF = _again(BOOK_AGAIN_BY_ITSELF, "accounting.total.book", job_only=True)


# ── After a restore of a sender (MF01) ───────────────────────────────────────

#: What "Take out" and "Book again" do for one total each; one press gives every
#: one of its group together (`totals_flow`). The ids they name are worked out
#: before the locks and once more behind them.
TAKE_OUT_TOTAL = "accounting.booking.take_out"
BOOK_RESTORED = "accounting.booking.book_restored"


@dataclass(frozen=True, slots=True)
class TakenOut:
    """A total's own entry "book:n", with the currency differences beside it."""

    record_id: UUID
    owner: str
    document_kind: str
    document_id: UUID
    entry_n: int
    receipts: tuple[UUID, ...]
    differences: tuple[UUID, ...]
    day: date
    reason: str


@dataclass(frozen=True, slots=True)
class Redone:
    """A payment that stays while its invoice is booked at another rate: only its
    currency difference is made again."""

    owner: str
    document_kind: str
    document_id: UUID
    entry: Entry
    differences: tuple[UUID, ...]
    day: date


@dataclass(frozen=True, slots=True)
class RestoredBooking:
    owner: str
    document_kind: str
    document_id: UUID
    entry: Entry
    posting_day: date
    entry_n: int
    receipts: tuple[UUID, ...]
    redone: tuple[Redone, ...] = ()


def _taken_targets(db: Session, tenant_id: UUID, value: TakenOut) -> Mapping:
    return {
        ReceivedTotal: value.receipts,
        FiscalPeriod: [_period_on(db, tenant_id, value.day)],
        JournalEntry: [value.record_id, *value.differences],
    }


def _take_out(locked: Locked, value: TakenOut, now: datetime) -> Sequence[Any]:
    receipts = locked.all(ReceivedTotal)
    for receipt in receipts:  # one from before it was noted gets its number
        receipt.entry_n = value.entry_n
    take_out_total(
        _db(receipts[0]),
        receipt=receipts[0],
        tenant_id=locked.tenant_id,
        owner=value.owner,
        kind=value.document_kind,
        document_id=value.document_id,
        day=value.day,
        reason=value.reason,
        actor_id=locked.actor_id,
    )
    for receipt in receipts:
        receipt.entry_n = 0
    return ()


TAKEN_OUT = Command(
    name=TAKE_OUT_TOTAL,
    module=module,
    permission="accounting.journal.post",
    action=TAKE_OUT_TOTAL,
    record=JournalEntry,
    find=_taken_targets,
    rule=_take_out,
    writes=(JournalEntry, *_POSTING, ReceivedTotal),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda value: value.record_id,
        end=JournalStatus.REVERSED.value,
        from_states=(JournalStatus.POSTED.value,),
    ),
    person_only=True,
)


def _restored_targets(db: Session, tenant_id: UUID, value: RestoredBooking) -> Mapping:
    days = {value.entry.day, value.posting_day, *(one.day for one in value.redone)}
    beside = [one for redone in value.redone for one in redone.differences]
    if value.entry.undoes is not None:  # what it takes back goes with it
        beside += [
            one.id
            for one in entries_of(db, tenant_id, *value.entry.undoes)
            if one.source_version.startswith("settles:")
        ]
    return {
        ReceivedTotal: value.receipts,
        FiscalPeriod: [_period_on(db, tenant_id, day) for day in days],
        JournalEntry: beside,
        RefusedBooking: _refusals_of(db, tenant_id, value),
    }


def _book_restored(
    locked: Locked, value: RestoredBooking, now: datetime
) -> Sequence[Any]:
    receipts = locked.all(ReceivedTotal)
    db = _db(receipts[0])
    if value.entry_n == 1:
        number = _ledger_book(
            db,
            locked.tenant_id,
            value,
            actor_id=locked.actor_id,
            posting_day=value.posting_day,
        )
    else:
        number = book_total_again(
            db,
            receipt=receipts[0],
            tenant_id=locked.tenant_id,
            owner=value.owner,
            kind=value.document_kind,
            document_id=value.document_id,
            entry=value.entry,
            actor_id=locked.actor_id,
            posting_day=value.posting_day,
        )
    row = db.scalar(
        select(JournalEntry).where(
            JournalEntry.tenant_id == locked.tenant_id, JournalEntry.number == number
        )
    )
    if row is None or booked_turn(row) != value.entry_n:
        raise ConflictError("The books changed: look again.", code="blocked")
    _note_receipts(locked, row)
    held = {one.id: one for one in locked.all(JournalEntry)}
    for one in value.redone:
        redo_difference(
            db,
            locked.tenant_id,
            (one.owner, one.document_kind, one.document_id),
            one.entry,
            [held[entry_id] for entry_id in one.differences],
            day=one.day,
            reason="Its invoice was booked again after a restore",
            actor_id=locked.actor_id,
        )
    return (row,)


RESTORED = Command(
    name=BOOK_RESTORED,
    module=module,
    permission="accounting.journal.post",
    action=BOOK_RESTORED,
    record=JournalEntry,
    find=_restored_targets,
    rule=_book_restored,
    writes=_BOOKING,
    stamp=lambda row: (row.posted_by, row.posted_at),
    effect=Effect(
        constraint="uq_journal_entries_source_identity",
        identity=_total_identity,
        content=lambda value: {"source_fingerprint": content_of(value.entry)},
        live=tuple(status.value for status in JournalStatus),
    ),
    person_only=True,
)


def _standing_of(db: Session, tenant_id: UUID, value: Any) -> list[JournalEntry]:
    return list(
        db.scalars(
            select(JournalEntry).where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.source_owner == value.owner,
                JournalEntry.source_document_kind == value.document_kind,
                JournalEntry.source_document_id == str(value.document_id),
                JournalEntry.status == JournalStatus.POSTED.value,
            )
        )
    )


def standing_entry(db: Session, tenant_id: UUID, order: Any) -> UUID | None:
    """One of the entries of a kept order's document that stand in the books."""
    value = KeptReversal(
        order.order_id,
        order.owner,
        order.kind,
        order.document_id,
        order.ended_on,
        "",
    )
    return next((row.id for row in _standing_of(db, tenant_id, value)), None)


def entry_day(db: Session, tenant_id: UUID, order: Any) -> date:
    """The latest day of what stands of a kept order's document: a reversal is
    never dated before it."""
    value = KeptReversal(
        order.order_id,
        order.owner,
        order.kind,
        order.document_id,
        order.ended_on,
        "",
    )
    return max(row.posting_date for row in _standing_of(db, tenant_id, value))


def open_day(db: Session, tenant_id: UUID, day: date) -> date | None:
    """``day`` where its month takes entries (open, or opens by itself now),
    else the first later day of a month that does; None: there is none."""
    today = company_day(db, tenant_id, datetime.now(UTC))
    due = set(service.due_months(db, TenantScope(tenant_id), on=today))
    months = db.scalars(
        select(FiscalPeriod)
        .where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.end_date >= day,
            FiscalPeriod.is_adjustment.is_(False),
        )
        .order_by(FiscalPeriod.start_date)
    )
    for month in months:
        if month.status == PeriodStatus.OPEN or month.id in due:
            return max(month.start_date, day)
    return None


def _months_since(db: Session, tenant_id: UUID, day: date) -> list[UUID]:
    return list(
        db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == tenant_id, FiscalPeriod.end_date >= day
            )
        )
    )


def _kept_reversal_targets(
    db: Session, tenant_id: UUID, value: KeptReversal
) -> Mapping:
    standing = _standing_of(db, tenant_id, value)
    ids = {value.record_id, *(row.id for row in standing)}
    since = min((row.posting_date for row in standing), default=value.day)
    return {
        FiscalPeriod: _months_since(db, tenant_id, since),
        JournalEntry: sorted(ids, key=str),
        RefusedBooking: _refusals_of(db, tenant_id, value),
    }


def _reverse_kept(locked: Locked, value: KeptReversal, now: datetime) -> Sequence[Any]:
    bound_ledger().reverse(
        _db(locked.all(JournalEntry)[0]),
        tenant_id=locked.tenant_id,
        owner=value.owner,
        kind=value.document_kind,
        document_id=value.document_id,
        day=value.day,
        reason=value.reason,
        actor_id=locked.actor_id,
    )
    return ()


KEPT_REVERSE = Command(
    name=REVERSE_KEPT,
    module=module,
    permission="accounting.settings.manage",
    action=REVERSE_KEPT,
    record=JournalEntry,
    find=_kept_reversal_targets,
    rule=_reverse_kept,
    writes=(JournalEntry, *_POSTING, RefusedBooking),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda value: value.record_id,
        end=JournalStatus.REVERSED.value,
        from_states=(JournalStatus.POSTED.value,),
    ),
)


# ── The actions of a journal ─────────────────────────────────────────────────


def _journal_period(db: Session, tenant_id: UUID, journal_id: UUID) -> Mapping:
    row = _journal_row(db, tenant_id, journal_id)
    return {FiscalPeriod: [row.fiscal_period_id]}


def _send_in(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    with _refusals():
        service.send_in_journal(
            _db(record), scope=_scope(locked), journal_id=record.id, at=now
        )
    return ()


def _approve(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    with _refusals():
        service.approve_journal(
            _db(record),
            scope=_scope(locked),
            journal_id=record.id,
            approved_by=locked.actor_id,
            at=now,
        )
    return ()


def _send_back(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    with _refusals():
        service.send_back_journal(
            _db(record), scope=_scope(locked), journal_id=record.id, at=now
        )
    return ()


def _taken_by_reopening(
    db: Session, journal: JournalEntry
) -> tuple[UUID | None, PeriodEvent | None]:
    """A reopened month takes what was made after it was reopened, and an earlier
    journal approved again since."""
    period = db.scalar(
        select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == journal.tenant_id,
            FiscalPeriod.id == journal.fiscal_period_id,
        )
    )
    reopened = None if period is None else service.reopening_of(db, period)
    if reopened is None:
        return None, None
    since = reopened.occurred_at
    if journal.created_at >= since or (
        journal.approved_at is not None and journal.approved_at >= since
    ):
        return period.reopen_token, reopened
    return None, None


def _post(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    db = _db(record)
    # asked again, with its month locked: the opening balances of a day may have
    # been booked while the draft waited, and they look at posted entries only
    if service._made_by_hand(db, record):
        days = (record.entry_date, record.posting_date)
        if why := before_the_books(db, locked.tenant_id, *days):
            # its day can't be changed any more
            raise ConflictError(
                f"{why} Void it (send it back first if it was approved). If the "
                "balances lack it, type it again with a later day.",
                code="blocked",
            )
    token, reopened = _taken_by_reopening(db, record)
    said = None
    if reopened is not None:
        said = (
            f"reopening {reopened.id} by {reopened.actor_ref}; by {locked.actor_id}"
        )[:255]
    with _refusals():
        service.post_journal(
            db,
            scope=_scope(locked),
            journal_id=record.id,
            approval_reference=said,
            posted_by=locked.actor_id,
            idempotency_key=f"post:{record.id}",
            idempotency_expires_at=None,
            posted_at=now,
            reopen_token=token,
        )
    return ()


# Where somebody else must approve voiding a journal, one person asks and
# another voids; where not, "Void" is one press, as ever.


def _second_voids(db: Session, tenant_id: UUID) -> bool:
    return resolve_strict(db, VOID_SECOND_PERSON, scope=SettingScope.tenant(tenant_id))


def _asking_offered(ctx: ListContext) -> bool:
    return _second_voids(ctx.db, ctx.tenant_id)


def _keeping_offered(ctx: ListContext) -> bool:
    """While the setting is on, or while an asking still stands."""
    if _second_voids(ctx.db, ctx.tenant_id):
        return True
    asked = select(JournalEntry.id).where(
        JournalEntry.tenant_id == ctx.tenant_id,
        JournalEntry.status == JournalStatus.DRAFT,
        JournalEntry.void_asked_by.is_not(None),
    )
    return ctx.db.scalar(asked.limit(1)) is not None


def _asked_already(locked: Locked, record: Any) -> str | None:
    return "Voiding was already asked." if record.void_asked_by else None


def _not_asked(locked: Locked, record: Any) -> str | None:
    return None if record.void_asked_by else "Nobody asked to void it."


def _ask_void(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    record.void_asked_by = locked.actor_id
    record.void_asked_at = now
    record.void_reason = value.reason
    return ()


def _keep_void(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    record.void_asked_by = record.void_asked_at = record.void_reason = None
    return ()


def _void_waits(locked: Locked, record: Any) -> str | None:
    db = _db(record)
    if not _second_voids(db, locked.tenant_id):
        return None
    if record.void_asked_by is None:
        return "Ask to void it first."
    if record.void_asked_by.casefold() == locked.actor_id.casefold():
        return "Somebody else must void it: you asked."
    # two people: a job acting for the second is not their press
    if running_job() is not None or person_asking(db) is None:
        return "Only a person does this."
    return None


def _void(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    second = _second_voids(_db(record), locked.tenant_id)
    with _refusals():
        service.void_draft_journal(
            _db(record),
            scope=_scope(locked),
            command=VoidDraftJournal(
                journal_id=record.id,
                reason=record.void_reason if second else value.reason,
                voided_by=record.void_asked_by if second else locked.actor_id,
                approved_by=locked.actor_id if second else None,
                # left empty, the contract names who asked
                approval_reference=f"by:{locked.actor_id}"[:255] if second else None,
            ),
            idempotency_key=f"void:{record.id}",
            idempotency_expires_at=None,
            voided_at=now,
        )
    return ()


def _reverse_day(db: Session, tenant_id: UUID, value: Act, now: datetime) -> date:
    return value.day or company_day(db, tenant_id, now)


def _reverse(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    token, reopening = opened_mark(
        _db(record),
        locked.tenant_id,
        _reverse_day(_db(record), locked.tenant_id, value, now),
    )
    with _refusals():
        service.reverse_journal(
            _db(record),
            scope=_scope(locked),
            command=ReverseJournal(
                journal_id=record.id,
                number=f"R-{record.number}"[:50],
                posting_date=_reverse_day(_db(record), locked.tenant_id, value, now),
                reason=value.reason,
                approval_reference=f"by {locked.actor_id}{reopening}"[:255]
                if token
                else None,
                reversed_by=locked.actor_id,
                reopen_token=token,
            ),
            idempotency_key=f"reverse:{record.id}",
            idempotency_expires_at=None,
            reversed_at=now,
        )
    return ()


def _reverse_targets(
    db: Session, tenant_id: UUID, journal_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    """Every month that may take the reversal: its own and any later one."""
    row = _journal_row(db, tenant_id, journal_id)
    return {
        FiscalPeriod: list(
            db.scalars(
                select(FiscalPeriod.id).where(
                    FiscalPeriod.tenant_id == tenant_id,
                    FiscalPeriod.end_date >= row.posting_date,
                )
            )
        )
    }


JOURNAL_ACTIONS = actions_of(
    JournalEntry,
    module=module,
    steps={
        "send_in": Step(rule=_send_in),
        "approve": Step(rule=_approve, person_only=True),
        "send_back": Step(rule=_send_back),
        "post": Step(writes=_POSTING, also=_journal_period, rule=_post),
        "ask_void": Step(
            rule=_ask_void,
            blocked=_asked_already,
            offered=_asking_offered,
            person_only=True,
        ),
        "keep_void": Step(
            rule=_keep_void, blocked=_not_asked, offered=_keeping_offered
        ),
        "void": Step(
            writes=(PeriodEvent,),
            also=_journal_period,
            blocked=_void_waits,
            rule=_void,
        ),
        "reverse": Step(
            writes=_POSTING,
            also=_reverse_targets,
            rule=_reverse,
            person_only=True,
        ),
    },
)


# ── Months ───────────────────────────────────────────────────────────────────


def _open(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    with _refusals():
        service.open_period(
            _db(record),
            scope=_scope(locked),
            period_id=record.id,
            actor_ref=locked.actor_id,
            occurred_at=now,
        )
    return ()


def _two_sides(record: Any) -> PeriodCloseEvidence:
    """What the system checks itself; closing refuses when it does not hold."""
    return PeriodCloseEvidence(
        (
            CloseCheck(
                code="two_sides_equal",
                passed=True,
                evidence_reference=f"ledger of month {record.id}",
                fingerprint=fingerprint_of({"month": str(record.id)}),
            ),
        )
    )


def _month_stops(locked: Locked, record: Any) -> str | None:
    return month_end.why_not(_db(record), record)


def _ask(act: str) -> Any:
    def rule(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
        reason = str(value.values.get("open_reason") or value.reason or "").strip()
        with _refusals():
            month_approval.ask(_db(record), locked, record, act, reason, now)
        return ()

    return rule


def _approval_asked(ctx: ListContext) -> bool:
    return month_approval.required(ctx.db, ctx.tenant_id)


def _open_reason(locked: Locked, record: Any, value: Act, act: str) -> str:
    """Why it goes ahead with a control open, where one is set to take a
    reason; refused without one. Where another person approves, the reason is
    the one it was asked with."""
    db = _db(record)
    said = str(value.values.get("open_reason") or "").strip()
    approved = month_approval.required(db, record.tenant_id)
    if approved:
        said = month_approval.reason_for(db, record.tenant_id, record.id, act, said)
    open_now = month_end.open_with_reason(db, record)
    if not open_now:
        return ""
    if not said:
        how = "Ask again, saying why." if approved else "Say why to go ahead."
        raise ConflictError(f"Still open: {', '.join(open_now)}. {how}", code="blocked")
    return said


def _close(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    why = _open_reason(locked, record, value, "close")
    approval = month_approval.clear(_db(record), locked, record, "close")
    month_end.remember(_db(record), record.tenant_id, now, only_new=True)
    kept = month_end.left_open(_db(record), record, now)
    with _refusals():
        service.soft_close_period(
            _db(record),
            scope=_scope(locked),
            period_id=record.id,
            evidence=_two_sides(record),
            actor_ref=locked.actor_id,
            approval_reference=approval,
            open_reason=why,
            occurred_at=now,
        )
    # said once per closing; a reopened month closed again says it again
    enqueue_event(
        _db(record),
        tenant_id=record.tenant_id,
        event_type=PERIOD_CLOSED,
        payload={
            "period_id": str(record.id),
            "start": record.start_date.isoformat(),
            "end": record.end_date.isoformat(),
        },
    )
    notices.tell(_db(record), record, notices.CLOSED, now)
    return kept


def _reopen(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    reason = value.reason
    if month_approval.required(_db(record), record.tenant_id):
        reason = month_approval.reason_for(
            _db(record), record.tenant_id, record.id, "reopen", str(reason or "")
        )
    approval = month_approval.clear(_db(record), locked, record, "reopen")
    with _refusals():
        service.reopen_period(
            _db(record),
            scope=_scope(locked),
            period_id=record.id,
            actor_ref=locked.actor_id,
            approval_reference=approval,
            reason=reason,
            occurred_at=now,
        )
    notices.tell(_db(record), record, notices.REOPENED, now)
    return ()


def _unlocked_before_year_end(db: Session, month: Any) -> str | None:
    """Where ``month`` ends its year: the first earlier month of that year that
    is not locked, by name."""
    last = db.scalar(
        select(FiscalYear.id).where(
            FiscalYear.tenant_id == month.tenant_id,
            FiscalYear.end_date == month.end_date,
        )
    )
    if last is None:
        return None
    return db.scalar(
        select(FiscalPeriod.name)
        .where(
            FiscalPeriod.tenant_id == month.tenant_id,
            FiscalPeriod.fiscal_year_id == last,
            FiscalPeriod.start_date < month.start_date,
            FiscalPeriod.status != PeriodStatus.LOCKED,
        )
        .order_by(FiscalPeriod.start_date)
        .limit(1)
    )


def _lock_stops(locked: Locked, record: Any) -> str | None:
    """A locked month takes no entry: the year's last month is not locked
    before the year's closing entry is in it, nor while an earlier month of the
    year could still be corrected."""
    earlier = _unlocked_before_year_end(_db(record), record)
    if earlier is not None:
        return f"{earlier} is not locked yet: lock the year's earlier months first."
    year = month_end.year_not_closed(_db(record), record.tenant_id, record.end_date)
    if year is not None:
        return (
            f"{year} is not closed: open this month again, close the year, "
            "close the month, then lock it."
        )
    return month_end.why_not(_db(record), record)


def _lock_month(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence:
    why = _open_reason(locked, record, value, "lock")
    approval = month_approval.clear(_db(record), locked, record, "lock")
    with _refusals():
        service.lock_period(
            _db(record),
            scope=_scope(locked),
            period_id=record.id,
            actor_ref=locked.actor_id,
            approval_reference=approval,
            open_reason=why,
            occurred_at=now,
        )
    return ()


_EVENT = (PeriodEvent,)
MONTH_ACTIONS = actions_of(
    FiscalPeriod,
    module=module,
    steps={
        "open": Step(writes=_EVENT, rule=_open),
        "close": Step(
            writes=(*_EVENT, MonthLeftOpen, MonthCheckAsked),
            rule=_close,
            blocked=_month_stops,
            person_only=True,
            # what would be left open is shown before the month is closed
            previews=True,
        ),
        "reopen": Step(writes=_EVENT, rule=_reopen, person_only=True),
        # asked again: what stops a close stops the lock
        "lock": Step(
            writes=_EVENT, rule=_lock_month, blocked=_lock_stops, person_only=True
        ),
        **{
            f"ask_{act}": Step(
                writes=_EVENT,
                rule=_ask(act),
                offered=_approval_asked,
                person_only=True,
            )
            for act in month_approval.ACTS
        },
    },
)


def open_months(
    ctx: ListContext,
    month_ids: Sequence[UUID],
    *,
    key_of: Callable[[UUID], Key],
) -> int:
    """One command per month, all saved or none."""
    if not month_ids:
        return 0
    command = MONTH_ACTIONS["open"]
    run_together(ctx, [(command, Act(i), key_of(i)) for i in month_ids])
    return len(month_ids)


__all__ = [
    "BOOK_AGAIN",
    "BOOK_AGAIN_BY_ITSELF",
    "BOOK_KEPT",
    "BOOK_RESTORED",
    "BOOK_TOTAL",
    "JOURNAL_ACTIONS",
    "KEPT",
    "KEPT_REVERSE",
    "MAKE",
    "MAKE_JOURNAL",
    "MONTH_ACTIONS",
    "RESTORED",
    "REVERSE_KEPT",
    "TAKEN_OUT",
    "TAKE_OUT_TOTAL",
    "TOTAL",
    "DailyTotal",
    "KeptBooking",
    "KeptReversal",
    "MakeJournal",
    "Redone",
    "RestoredBooking",
    "TakenOut",
    "book_daily_total",
    "make_journal",
    "open_months",
]
