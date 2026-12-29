"""Another application's daily totals, read through the integrator and booked.

For an application that takes them in: it composes ``module_with_totals`` in
place of ``module``. The flow is off until a person switches it on for a
connection. A record that is read only queues this module's own task; the task
books it, with the one right it declares. A total says which module's roles its
lines name; a module whose roles this application does not know is refused by
the ledger. A line that names another application's account is refused.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connection_retired, connections_of, installations
from dotmac_integration.flows import FLOW_POINT, FlowSpec, RecordRefused
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.booking import Entry, LedgerRefusal, Line, bound_ledger
from dotmac_kernel.commands import Command, Key, lock_together, run_together
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobOutcome, JobSpec, TaskSpec
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money_checks import register_money_checks
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import STAFF, LocalizedText
from dotmac_posting_contracts import (
    CATALOGUES,
    ROLE_PREFIX,
    DailyTotalSaid,
    SaidDocument,
    SaidLine,
    UnreadableTotal,
    read_daily_total,
)
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting import (
    after_press,
    book_again,
    commands,
    day_vat,
    first_total,
    ledger,
    refused_deliveries,
    service,
    total_check,
    totals_restore,
)
from dotmac_accounting.commands import (
    DailyTotal,
    Redone,
    RestoredBooking,
    TakenOut,
    book_daily_total,
)
from dotmac_accounting.contracts import JournalLineInput, JournalStatus
from dotmac_accounting.control_figures import (
    ARRIVED,
    AT_THE_CLOSE,
    BACK,
    CONTROL_FIGURES,
    ENDED,
    LATE_HOURS,
    LOST,
    WORDS,
    note_total,
)
from dotmac_accounting.ledger import left_to_opening, own_ledger, restored_turn
from dotmac_accounting.manifest import BOOKS_POINT, module
from dotmac_accounting.models import (
    Account,
    JournalEntry,
    JournalLine,
    ReceivedTotal,
    RefusedBooking,
)
from dotmac_accounting.money_checks import KEPT_WHOLE, WAITS
from dotmac_accounting.month_end import OPEN_POINT
from dotmac_accounting.notices import tell_unknown
from dotmac_accounting.refused_entry import entry_from
from dotmac_accounting.roles import with_accounts
from dotmac_accounting.total_vat import (
    APART,
    FILING_CHECK,
    MONTH_ITEM,
    NEVER_SOLD,
    NOT_READ,
    RUNNING,
    TOTAL_TAX_WORDS,
    UNREAD,
    VAT_REGISTER_POINT,
    offer_vat_job,
    place,
    put_in,
    take_out,
    vat_of,
    words,
)

_TASK: Final = "accounting:book_daily_total"


class TotalArgs(BaseModel):
    content: dict[str, object]
    #: The sender's own id of the total as it first came, whatever connection it
    #: came by; "" for one queued before this was said.
    source: str = ""
    #: It has been said once that this one waits.
    waiting: bool = False


#: How often a total that waits looks again for what it pays off.
_LOOK_AGAIN: Final = timedelta(minutes=15)


class NotRoles(ValueError):
    pass


def readable(content: object) -> DailyTotalSaid:
    """What one total says, or a `ValueError`: what can't be read gives neither an
    entry nor its VAT. What is read but has no place here gives its VAT, and an open
    line that the close of the month names."""
    said = read_daily_total(content)
    if said.lines:
        try:
            entry_of(said, as_sent=True)  # its two sides, a line's one side, its rate
        except ValueError as why:  # the road's own words, with nothing of the message
            raise UnreadableTotal(str(why)) from why
    return said


def entry_of_total(
    content: object,
    mapped: Mapping[str, str] | None = None,
    *,
    as_sent: bool = False,
) -> Entry:
    """The entry one total says; ``content``: the message as it came."""
    return entry_of(read_daily_total(content), mapped, as_sent=as_sent)


def entry_of(
    said: DailyTotalSaid,
    mapped: Mapping[str, str] | None = None,
    *,
    as_sent: bool = False,
) -> Entry:
    """The entry one total says. Only lines that name a role are taken.
    ``mapped``: the sender's words for a tax that are others here. ``as_sent``:
    to keep a refused total; a line that names an account or a dimension gets a
    role no catalogue has, so it is never booked."""
    lines = []
    for line in said.lines:
        role, keys = line.role, line.keys
        if role is None or not total_check.names_a_role(line):
            if not as_sent:
                raise NotRoles(total_check.NOT_ROLES)
            role, keys = total_check.UNTAKEN, tuple(dict(keys).items())
        lines.append(
            Line(
                role=role,
                debit=line.debit,
                credit=line.credit,
                keys=tuple(
                    (name, (mapped or {}).get(value, value))
                    if name == "tax_code_id"
                    else (name, value)
                    for name, value in keys
                ),
                settles=_named(line.pays_off),
            )
        )
    return Entry(
        said.day,
        said.currency,
        tuple(lines),
        said.rate,
        may_post_later=said.may_post_later,
        undoes=_named(said.undoes),
    )


def _named(document: SaidDocument | None) -> tuple[str, str, UUID] | None:
    return None if document is None else (document.owner, document.kind, document.id)


def _keep_words(db: Session, tenant_id: UUID, received: ReceivedTotal) -> None:
    """The words in force when this total first came, by any connection."""
    if received.tax_words is not None:
        return
    first = _words_of(db, tenant_id, received.total_id)
    received.tax_words = dict(words(db, tenant_id) if first is None else first)
    db.flush()


def _words_of(db: Session, tenant_id: UUID, total_id: str | None) -> dict | None:
    if not total_id:
        return None
    row = ReceivedTotal
    return db.scalar(
        select(row.tax_words)
        .where(
            row.tenant_id == tenant_id,
            row.total_id == total_id,
            row.tax_words.is_not(None),
        )
        .order_by(row.received_at)
        .limit(1)
    )


def _connection_retired(
    db: Session, tenant_id: UUID, sender: str
) -> tuple[date | None, ...]:
    if not connection_retired(db, tenant_id, UUID(sender)):
        return ()
    connected = installations(tenant_id)
    at = db.scalar(
        select(connected.retired_at).where(
            connected.tenant_id == tenant_id, connected.id == UUID(sender)
        )
    )
    return (None if at is None else company_day(db, tenant_id, at),)


ENDED.append(_connection_retired)


def _running(db: Session, tenant_id: UUID) -> list[tuple[str, date | None]]:
    connected = installations(tenant_id)
    found = []
    for one in sorted(connections_of(db, tenant_id, "daily_totals"), key=str):
        at = db.scalar(
            select(connected.enabled_at).where(
                connected.tenant_id == tenant_id, connected.id == one
            )
        )
        day = None if at is None else company_day(db, tenant_id, at)
        found.append((str(one), day))
    return found


RUNNING.append(_running)
register_money_checks(first_total.CHECK)
ARRIVED.append(totals_restore.arrived)
commands.RECEIPTS.append(totals_restore.receipts_of)
book_again.CLAIMS.append(sys.modules[__name__])
WORDS.append(totals_restore.words_against)
BACK.append(totals_restore.back)
LOST.append(totals_restore.lost_without_content)
AT_THE_CLOSE.append(totals_restore.at_the_close)
UNREAD.append(totals_restore.not_read_since_restore)


def _never_sold(db: Session, tenant_id: UUID, last: date) -> str:
    """Why no return up to ``last`` is filed: a total that is not in the ledger, with
    an open line or not looked at yet, takes back what no total that counts sells. One
    only not booked, whose sale counts, leaves the register right and holds nothing
    (N3a, P1)."""
    for row in after_press.not_in_ledger(totals_restore, db, tenant_id, last):
        if not after_press.never_sold(totals_restore, db, tenant_id, row):
            continue
        said = (
            f"the {row.currency} daily total number {row.number} of {row.day} takes a "
            "sale back that no total here says, while its VAT is in the register: the "
            "sender has to say that sale"
        )
        if row.listed:
            said += ", or a person says with 'Does it count?' that this one does not"
        return said
    return ""


NEVER_SOLD.append(_never_sold)


def _days_apart(db: Session, tenant_id: UUID, first: date, last: date) -> list[Any]:
    return after_press.days_apart(totals_restore, db, tenant_id, first, last)


APART.append(_days_apart)


def _unknown_word(message: object) -> str:
    kept = total_check.unknown_word(message)
    return "" if kept is None else kept.unknown


def not_readable(message: object) -> str:
    """Why a total that is kept can't be read; "": it can."""
    try:
        readable(message)
    except ValueError as why:
        return str(why)
    return ""


def _not_read(message: object) -> str:
    """Why the VAT of a kept total is not taken. An update that knows its word may
    still not be able to read the rest."""
    if message is None:
        return ""  # its content was not kept
    if word := _unknown_word(message):
        return f"this application does not know {word}. Update it"
    why = not_readable(message)
    return f"it can't be read: {why}" if why else ""


NOT_READ.append(_not_read)


def judge_job(db: Session, scope: Any, context: Any) -> Any:
    """What waits after a restore of a sender first, then the VAT of totals."""
    from dotmac_durable_timers import enqueue_task

    if context.tenant_id is not None:
        # a press is deciding: neither this nor the VAT retry this time
        if not restored_turn(db, context.tenant_id, wait=False):
            return JobOutcome(counters={"skipped_for_a_press": 1})
        for row in totals_restore.judge(db, context.tenant_id):
            source = row.total_id or row.sender
            if row.message is None:  # told since the restore, so it has one
                raise RuntimeError(f"total {source} was told without a message")
            enqueue_task(
                db,
                tenant_id=context.tenant_id,
                task=_TASK,
                args=TotalArgs(content=row.message, source=source),
                dedupe_key=f"accounting.total:{row.sender}:{source}",
            )
    return offer_vat_job(db, scope, context)


def queue_total(db: Session, record: Any) -> None:
    """In the save that takes the record in."""
    from dotmac_durable_timers import enqueue_task

    said = record.payload
    if said.get("deleted"):
        raise RecordRefused("a total is never removed")
    # refused whole before anything is kept, so that its number is missing: where it
    # can't be read, and where its number already said other
    unknown = _not_known(said["record"])
    received = note_total(db, record)
    _keep_words(db, record.tenant_id, received)
    # the id of its first telling: a sender restored from a backup makes the
    # same total again under another row id (D-1801)
    source = received.total_id or str(said["id"])
    if received.counts is False or received.entry_n == 0:
        return  # a person said no, or it was taken out: only a press books it
    if unknown:
        tell_unknown(db, record.tenant_id, received, unknown, datetime.now(UTC))
    if received.held or received.booked_number:
        # kept after a restore, or the lost one made again: nothing to book
        place(db, record.tenant_id, received, datetime.now(UTC))
        return
    enqueue_task(
        db,
        tenant_id=record.tenant_id,
        task=_TASK,
        args=TotalArgs(content=said["record"], source=source),
        dedupe_key=f"accounting.total:{record.installation_id}:{source}",
    )
    # its VAT has its own outcome, whether or not the journal books
    place(db, record.tenant_id, received, datetime.now(UTC))


def take_total(db: Session, record: Any) -> None:
    """The flow's ``apply``: what can't be read is refused in words."""
    try:
        queue_total(db, record)
    except UnreadableTotal as why:
        raise RecordRefused(f"it can't be read: {why}") from why


def _not_known(message: object) -> str:
    """What an update of this application may know; "": nothing. A `ValueError`
    where the message can't be read, unless a word is unknown: that one may say how
    the rest is read, so the total is kept whole."""
    if word := _unknown_word(message):
        return word
    kept = total_check.unknown(readable(message))
    return "" if kept is None else kept.unknown


def _mapped(db: Session, tenant_id: UUID, args: TotalArgs) -> Mapping[str, str]:
    kept = _words_of(db, tenant_id, args.source)
    return words(db, tenant_id) if kept is None else kept


def book_total(db: Session, args: TotalArgs, context: Any) -> None:
    job = running_job()
    if context.tenant_id is None or job is None:
        raise RuntimeError("this task is started by the job runner only")
    if not args.content["lines"]:
        return  # only VAT: nothing to book
    said = read_daily_total(args.content)
    # before any account is looked up
    kept = total_check.not_taken(db, context.tenant_id, said)
    mapped = _mapped(db, context.tenant_id, args)
    entry = entry_of(said, mapped, as_sent=kept is not None)
    own = said.document
    total = DailyTotal(
        document=None if own is None else (own.kind, own.id),
        owner=said.owner,
        entry=entry,
        tenant_id=context.tenant_id,
        number=said.number,
        source=args.source,
    )
    aside = totals_restore.set_aside(db, context.tenant_id, args.source)
    if aside == "":
        return  # a person booked another total of its day
    if _kept_whole(db, total) and not aside:
        return  # told again: a person books it
    if kept is not None and _stands(db, total):
        kept = None  # booked before this was asked: what stands stays
    refused = aside or ("" if kept is None else f"{KEPT_WHOLE}{kept.why}")
    if refused:
        # with everything else that is not booked, not a failed task
        own_ledger().not_booked(
            db,
            tenant_id=total.tenant_id,
            owner=total.owner,
            kind=total.document_kind,
            document_id=total.document_id,
            entry=total.entry,
            reason=refused,
            actor_id=job,
            total=total.number,
        )
        if not aside:  # never booked here, so a person may have to say it is not one
            _listed_where_never_sold(db, total.tenant_id, args.source)
        return
    if _waits(db, args, total, job):
        return
    ctx = ListContext(
        db=db,
        tenant_id=context.tenant_id,
        actor=None,
        actor_id=job,
        now=datetime.now(UTC),
        permissions=frozenset(),
        audience=STAFF,
    )
    # Refused: kept with what is not booked, where it shows and is sent again.
    key = Key("job", f"{total.document_id}")
    takes_back = totals_restore._documents_with(args.content, "end")
    if not takes_back or _stands(db, total):
        book_daily_total(ctx, total, key=key)
        return
    why = ""
    try:
        with db.begin_nested():
            book_daily_total(ctx, total, key=key)
            why = after_press.one_booked(
                totals_restore,
                db,
                total.tenant_id,
                totals_restore.of_source(db, total.tenant_id, args.source),
            )
            if why:
                raise _refuse(why)
    except ConflictError:
        if not why:
            raise
        # it would take back what no total that stands sells: nothing of it stays
        own_ledger().not_booked(
            db,
            tenant_id=total.tenant_id,
            owner=total.owner,
            kind=total.document_kind,
            document_id=total.document_id,
            entry=total.entry,
            reason=why,
            actor_id=job,
            total=total.number,
        )
        _listed_where_never_sold(db, total.tenant_id, args.source)


def _stands(db: Session, total: DailyTotal) -> bool:
    standing = bound_ledger().booked(
        db,
        tenant_id=total.tenant_id,
        owner=total.owner,
        kind=total.document_kind,
        document_id=total.document_id,
    )
    return standing is not None


def _kept_whole(db: Session, total: DailyTotal) -> bool:
    """Whether its line is open for what it says, and not for an account."""
    line = RefusedBooking
    return (
        db.scalar(
            service.open_refusals(total.tenant_id)
            .where(
                line.owner == total.owner,
                line.document_kind == total.document_kind,
                line.document_id == str(total.document_id),
                line.reason.startswith(KEPT_WHOLE, autoescape=True),
            )
            .with_only_columns(line.id)
            .limit(1)
        )
        is not None
    )


def _listed_where_never_sold(db: Session, tenant_id: UUID, source: str) -> bool:
    row = totals_restore.of_source(db, tenant_id, source)
    totals_restore.list_never_sold(db, tenant_id, row)
    return row is not None and bool(row.held)


def _waits(db: Session, args: TotalArgs, total: DailyTotal, actor: str) -> bool:
    """A payment whose invoice, or a reversal whose sale, is not in the books yet
    waits for it: kept with
    the reason, looked at again by itself, never refused for a person to send."""
    books = bound_ledger()
    if books.booked(
        db,
        tenant_id=total.tenant_id,
        owner=total.owner,
        kind=total.document_kind,
        document_id=total.document_id,
    ):
        return False  # told again after a restore: what stands waits for nothing
    wanted = totals_restore.taken_from(db, total.tenant_id, args.content, args.source)
    if wanted is not None and wanted[1]:
        # a person left the sale out: it will never come, also where one foreign
        # document is taken back (D-2359). Tried no more, a person decides
        totals_restore.for_a_person(db, total.tenant_id, args.source)
        return True
    # what it pays off, and the document it takes back, are booked first
    needed = [line.settles for line in total.entry.lines if line.settles is not None]
    if total.entry.undoes is not None:
        needed.append(total.entry.undoes)
    missing = next(
        (
            (owner, kind, document_id)
            for owner, kind, document_id in needed
            if not left_to_opening(db, total.tenant_id, owner, document_id)
            and books.booked(
                db,
                tenant_id=total.tenant_id,
                owner=owner,
                kind=kind,
                document_id=document_id,
            )
            is None
        ),
        None,
    )
    if missing is None and wanted is None:
        return False
    if _listed_where_never_sold(db, total.tenant_id, args.source):
        return True  # a sale of it will not come by itself: a person decides
    if missing is not None:
        for_what = f"{missing[1]} {missing[2]}"
    else:
        # a sum that takes back a sale waits for the total that holds the sale
        assert wanted is not None
        for_what = f"what it takes back, number {wanted[0]}"
    from dotmac_durable_timers import enqueue_task

    if not args.waiting:  # once: its age is counted from here
        own_ledger().not_booked(
            db,
            tenant_id=total.tenant_id,
            owner=total.owner,
            kind=total.document_kind,
            document_id=total.document_id,
            entry=total.entry,
            reason=f"{WAITS} {for_what}",
            actor_id=actor,
            total=total.number,
        )
    enqueue_task(
        db,
        tenant_id=total.tenant_id,
        task=_TASK,
        args=TotalArgs(content=args.content, source=args.source, waiting=True),
        run_at=datetime.now(UTC) + _LOOK_AGAIN,
        dedupe_key=f"accounting.total.wait:{total.document_id}",
    )
    return True


# ── What a person's press does after a restore of the sender (MF01) ───────────
#
# Each total of the group that doesn't count goes out of the ledger and the VAT
# register, each that counts comes in, by entries of its own and in one save.
# Exactly that is shown first, worked out by reading only, and the press is refused
# without it. Everything is posted on open days; a closed or filed month never
# changes. A total that stands and counts is not touched and never valued again.

_ZERO: Final = Decimal(0)
_CENT: Final = Decimal("0.01")
_REASON: Final = "The sender was restored and does not say this total any more"

#: (owner, kind, id)
_Document = tuple[str, str, UUID]


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


@dataclass(frozen=True, slots=True)
class Plan:
    view: totals_restore.View
    group: tuple[ReceivedTotal, ...]
    #: By receipt: what `View.asks` said of it.
    asks: dict[UUID, str]
    outs: tuple[TakenOut, ...]
    books: tuple[RestoredBooking, ...]
    #: Those the posting rules book as nothing.
    nothing: tuple[DailyTotal, ...]

    def calls(self, line_id: UUID, key: str) -> list[tuple[Command, Any, Key]]:
        """What pays off goes out before what it pays off, and comes in after."""
        steps = [(commands.TAKEN_OUT, one) for one in self.outs]
        steps += [(commands.RESTORED, one) for one in self.books]
        return [
            (command, value, Key("form", f"restored:{line_id}:{at}:{key}"[:200]))
            for at, (command, value) in enumerate(steps)
        ]


def _pays(row: ReceivedTotal) -> int:
    """0: a document or a day's sum; 1: it pays one off; 2: it takes one back."""
    said = row.message or {}
    return 2 if said.get("undoes") else 1 if said.get("settles") else 0


def _undone(row: ReceivedTotal) -> _Document | None:
    said = row.message or {}
    gone = said.get("undoes")
    return None if gone is None else (said["owner"], str(gone[0]), UUID(gone[1]))


def _paid(row: ReceivedTotal) -> set[_Document]:
    said = row.message or {}
    return {
        (str(owner), str(kind), UUID(ident))
        for _, owner, kind, ident in said.get("settles", ())
    }


def _name(row: ReceivedTotal) -> str:
    return f"number {row.number} of {row.day} ({row.currency} {row.amount})"


def _receipts(
    view: totals_restore.View, row: ReceivedTotal, total: DailyTotal
) -> tuple:
    """Every receipt of this total, by whatever connection it came."""
    ids = {one.id for one in view.same(row) if one.replaced_by is None}
    ids |= set(totals_restore.receipts_of(view.db, view.tenant_id, total))
    return tuple(sorted(ids, key=str))


def _open_day(view: totals_restore.View, since: date) -> date:
    day = commands.open_day(view.db, view.tenant_id, since)
    if day is None:
        raise _refuse(f"No month from {since} takes entries: open one first.")
    return day


def _differences(
    db: Session, tenant_id: UUID, document: _Document
) -> list[JournalEntry]:
    return [
        one
        for one in ledger.entries_of(db, tenant_id, *document)
        if one.source_version.startswith("settles:")
    ]


def _taken_out(view: totals_restore.View, row: ReceivedTotal) -> TakenOut | None:
    entry, _ = view.stands(row)
    if entry is None:
        return None  # its VAT only
    if _undone(row) is not None:
        raise _refuse(
            f"{_name(row).capitalize()} took back a foreign document with its "
            "currency difference, so it is not taken out by itself. Say with 'Does "
            "it count?' that it stays, and make the document again at the sender."
        )
    total = totals_restore._document(view.db, view.tenant_id, row)
    document = (total.owner, total.document_kind, total.document_id)
    beside = _differences(view.db, view.tenant_id, document)
    since = max(one.posting_date for one in (entry, *beside))
    return TakenOut(
        record_id=entry.id,
        owner=total.owner,
        document_kind=total.document_kind,
        document_id=total.document_id,
        entry_n=ledger.booked_turn(entry),
        receipts=_receipts(view, row, total),
        differences=tuple(sorted((one.id for one in beside), key=str)),
        day=_open_day(view, since),
        # a person's word may be against what the sender says
        reason=(row.counts_why if row.counts is False else "") or _REASON,
    )


def _taken_here(
    db: Session, tenant_id: UUID, row: ReceivedTotal, total: DailyTotal
) -> None:
    """A total that is not taken for what it says, or that has no account, is not
    booked, and then nothing of its group is."""
    known = ledger.own_ledger().catalogues
    try:
        said = read_daily_total(row.message)
        if kept := total_check.not_taken(db, tenant_id, said):
            raise LedgerRefusal(kept.why)
        if known is None or total.owner not in known.owners():
            raise LedgerRefusal(f"these books do not take what {total.owner} says")
        with_accounts(db, tenant_id, total.owner, known, total.entry.lines)
    except LedgerRefusal as why:
        raise _refuse(
            f"{_name(row).capitalize()} can't be booked, so nothing of its group is "
            f"put right: {str(why).rstrip('.')}."
        ) from why


def _booked(
    view: totals_restore.View, row: ReceivedTotal, out: set[UUID]
) -> RestoredBooking | DailyTotal:
    """The booking of one that counts; the total itself where its rules book
    nothing."""
    db, tenant_id = view.db, view.tenant_id
    total = totals_restore._document(db, tenant_id, row)
    _taken_here(db, tenant_id, row, total)
    if commands.books_nothing(db, tenant_id, total):
        return total
    document = (total.owner, total.document_kind, total.document_id)
    newest = ledger.newest_booked(db, tenant_id, *document)
    if newest is None:
        turn = 1
    elif newest.id in out or newest.status == JournalStatus.REVERSED:
        turn = ledger.booked_turn(newest) + 1
    else:
        raise _refuse(
            f"The document of {_name(row)} is in the books as {newest.number} by "
            "another total. Say with 'Does it count?' which of them does not."
        )
    return RestoredBooking(
        owner=total.owner,
        document_kind=total.document_kind,
        document_id=total.document_id,
        entry=total.entry,
        posting_day=_open_day(view, total.entry.day),
        entry_n=turn,
        receipts=_receipts(view, row, total),
    )


def _foreign(db: Session, tenant_id: UUID) -> list[tuple[ReceivedTotal, JournalEntry]]:
    """Every foreign total that pays off or takes back a document, with the entry
    it stands by; each once."""
    row = ReceivedTotal
    found: dict[UUID, tuple[ReceivedTotal, JournalEntry]] = {}
    for one in db.scalars(
        select(row)
        .where(
            row.tenant_id == tenant_id,
            row.rate != "",
            row.message.is_not(None),
            row.replaced_by.is_(None),
        )
        .order_by(row.received_at)
    ):
        if totals_restore.unread(one):
            continue  # it has no entry, and what it pays off can't be told
        if _paid(one) or _undone(one) is not None:
            entry = totals_restore.own_entry(db, tenant_id, one)
            if entry is not None:
                found.setdefault(entry.id, (one, entry))
    return list(found.values())


def _on_its_accounts(
    db: Session, tenant_id: UUID, total: DailyTotal, booked: JournalEntry
) -> Any:
    """The payment's entry with the accounts it was booked on: a rule changed since
    moves nothing that stands."""
    entry = total.entry
    lines = with_accounts(
        db, tenant_id, total.owner, ledger.own_ledger().catalogues, entry.lines
    )
    held = db.scalars(
        select(JournalLine).where(
            JournalLine.tenant_id == tenant_id, JournalLine.journal_id == booked.id
        )
    ).all()
    found = []
    for line in lines:
        if line.settles is None:
            found.append(line)
            continue
        on = {
            one.account_id
            for one in held
            if (one.debit, one.credit) == (line.debit, line.credit)
        }
        if line.account_id not in on:
            if len(on) != 1:
                raise _refuse(
                    f"Which account entry {booked.number} paid off is not certain, so "
                    "its currency difference can't be made again here."
                )
            line = replace(line, account_id=on.pop())
        found.append(line)
    return replace(entry, lines=tuple(found))


def _with_payments(
    view: totals_restore.View,
    outs: Sequence[TakenOut],
    books: Sequence[RestoredBooking],
) -> list[RestoredBooking]:
    """Each foreign invoice whose rate changes takes the payments that stay with
    it: their currency difference is made again. Where the invoice goes and none
    comes, a payment that stays is refused."""
    db, tenant_id = view.db, view.tenant_id
    going = {one.record_id for one in outs}
    leaves = {
        (one.owner, one.document_kind, one.document_id): one
        for one in outs
        if one.document_kind != commands._TOTAL_KIND
    }
    comes = {(one.owner, one.document_kind, one.document_id): one for one in books}
    touched = {doc for doc in (*leaves, *comes) if doc[1] != commands._TOTAL_KIND}
    if not touched:
        return list(books)
    standing = [
        (row, entry) for row, entry in _foreign(db, tenant_id) if entry.id not in going
    ]
    undone = {_undone(row) for row, _ in standing}
    undone |= {one.entry.undoes for one in books}  # its booking takes it back
    redone: dict[_Document, list[Redone]] = {}
    for row, entry in standing:
        for document in sorted(touched & (_paid(row) | {_undone(row)}), key=str):
            old = leaves.get(document)
            new = comes.get(document)
            if new is None:
                raise _refuse(
                    f"{_name(row).capitalize()} pays off or takes back a foreign "
                    f"document that would go while it stays, entry {entry.number}. "
                    "Say with 'Does it count?' that the document stays until the "
                    "sender has it again, or that this one does not count either."
                )
            was = None if old is None else db.get(JournalEntry, old.record_id)
            if was is not None and was.exchange_rate == ledger._rate(new.entry):
                continue
            if _undone(row) == document:
                raise _refuse(
                    f"{_name(row).capitalize()} took this document back at its old "
                    f"rate, entry {entry.number}. Say with 'Does it count?' that it "
                    "does not count, or keep the document as it was."
                )
            total = totals_restore._document(db, tenant_id, row)
            payment = (total.owner, total.document_kind, total.document_id)
            if payment in undone:
                continue  # taken back, its difference with it
            beside = _differences(db, tenant_id, payment)
            if any(payment == (o.owner, o.document_kind, o.document_id) for o in books):
                continue  # booked in this press, at the new rate
            redone.setdefault(document, []).append(
                Redone(
                    *payment,
                    entry=_on_its_accounts(db, tenant_id, total, entry),
                    differences=tuple(sorted((one.id for one in beside), key=str)),
                    day=_open_day(
                        view, max(one.posting_date for one in (entry, *beside))
                    ),
                )
            )
    # one payment of two invoices that both change is made again once, after both
    last: dict[_Document, _Document] = {}
    order = [(o.owner, o.document_kind, o.document_id) for o in books]
    for document in order:
        for one in redone.get(document, ()):
            last[one.owner, one.document_kind, one.document_id] = document
    return [
        replace(
            one,
            redone=tuple(
                it
                for it in redone.get(document, ())
                if last[it.owner, it.document_kind, it.document_id] == document
            ),
        )
        for one, document in zip(books, order, strict=True)
    ]


def plan_of(
    db: Session, tenant_id: UUID, line: RefusedBooking, *, lock: bool = True
) -> Plan:
    found = totals_restore.of_line(db, tenant_id, line, lock=lock)
    if found is None:
        raise _refuse("Only a daily total listed after a restore is put right here.")
    view, row = found
    group = view.group(row)
    asks = {one.id: view.asks(one) for one in group}
    for one in group:
        if asks[one.id] == totals_restore.ASK:
            raise _refuse(
                f"Whether the sender still has {_name(one)} is not known. Say it "
                "first with 'Does it count?'."
            )
        if one.held == totals_restore._WAITS_TO_BE_JUDGED:
            raise _refuse(
                f"{_name(one).capitalize()} waits until the sender's lists are read."
            )
    if why := totals_restore.shared_part(view, group):
        raise _refuse(why)
    if not any(asks.values()):
        raise _refuse("Nothing is left to put right here: look again.")
    leaving = [one for one in group if asks[one.id] == totals_restore.OUT]
    coming = [one for one in group if asks[one.id] == totals_restore.BOOK]
    for one in coming:
        if why := view.unread(one):
            raise _refuse(
                f"{_name(one).capitalize()} can't be booked, so nothing of its group "
                f"is put right. It can't be read here: {why}."
            )
    outs = [
        step
        for one in sorted(leaving, key=lambda r: (-_pays(r), r.day, r.number))
        if (step := _taken_out(view, one)) is not None
    ]
    made = [
        _booked(view, one, {out.record_id for out in outs})
        for one in sorted(coming, key=lambda r: (_pays(r), r.day, r.number))
        if totals_restore._bookable(one)
    ]
    books = [one for one in made if isinstance(one, RestoredBooking)]
    if why := day_vat.split(view, group):
        raise _refuse(why)
    whys = [
        totals_restore.without_its_sale(view, one, coming, leaving) for one in coming
    ]
    whys.append(totals_restore.left_without_its_sale(view, leaving, coming))
    if why := next(filter(None, whys), ""):
        raise _refuse(f"Nothing was done. {why}")
    return Plan(
        view,
        tuple(group),
        asks,
        tuple(outs),
        tuple(_with_payments(view, outs, books)),
        tuple(one for one in made if isinstance(one, DailyTotal)),
    )


# ── What is shown ────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _Shown:
    db: Session
    tenant_id: UUID
    functional: str
    #: (what, account, debit, credit, currency, rate, day)
    lines: list[tuple[str, UUID, Decimal, Decimal, str, Decimal, date]]
    #: By account: debit less credit in the books' currency, as the ledger keeps it.
    books: dict[UUID, Decimal] = field(default_factory=dict)
    #: The accounts a line at another rate than 1 moves.
    foreign: set[UUID] = field(default_factory=set)

    def reversed(self, entry_id: UUID, day: date) -> None:
        entry = self.db.get(JournalEntry, entry_id)
        assert entry is not None
        for line in self.db.scalars(
            select(JournalLine)
            .where(
                JournalLine.tenant_id == self.tenant_id,
                JournalLine.journal_id == entry_id,
            )
            .order_by(JournalLine.line_number)
        ):
            self.lines.append(
                (
                    f"Taken out, entry {entry.number}",
                    line.account_id,
                    line.credit,
                    line.debit,
                    entry.currency_code,
                    entry.exchange_rate,
                    day,
                )
            )
            self.moved(
                line.account_id,
                line.credit_functional - line.debit_functional,
                entry.exchange_rate,
            )

    def booked(
        self, what: str, lines: Sequence[Line], currency: str, rate: Decimal, day: date
    ) -> None:
        held = service._functional(
            tuple(
                JournalLineInput(one.account_id, debit=one.debit, credit=one.credit)
                for one in lines
            ),
            rate,
        )
        for one, (debit, credit) in zip(lines, held, strict=True):
            self.lines.append(
                (what, one.account_id, one.debit, one.credit, currency, rate, day)
            )
            self.moved(one.account_id, debit - credit, rate)

    def moved(self, account: UUID, net: Decimal, rate: Decimal) -> None:
        self.books[account] = self.books.get(account, _ZERO) + net
        if rate != 1:
            self.foreign.add(account)

    def difference(self, what: str, entry: Any, rates: Any, day: date) -> None:
        """The currency difference `ledger._exchange_difference` makes."""
        if entry.currency == self.functional:
            return
        total = _ZERO
        for line in entry.lines:
            if line.settles is None:
                continue
            at = rates(line.settles, line.account_id, entry.currency)
            move = ((line.debit - line.credit) * (at - ledger._rate(entry))).quantize(
                _CENT, ROUND_HALF_UP
            )
            total += move
            self._add(what, line.account_id, move, day)
        if total:
            try:
                against = ledger.named_account(
                    self.db, self.tenant_id, ledger.EXCHANGE_DIFFERENCE
                )
            except ValueError as exc:
                raise _refuse(str(exc)) from exc
            self._add(what, against, -total, day)

    def _add(self, what: str, account: UUID, net: Decimal, day: date) -> None:
        if net:
            sides = (max(net, _ZERO), max(-net, _ZERO))
            self.lines.append((what, account, *sides, self.functional, Decimal(1), day))
            self.moved(account, net, Decimal(1))


def _rates(plan: Plan) -> Any:
    """The rate a paid document stands at once the press is done."""
    db, tenant_id = plan.view.db, plan.view.tenant_id
    coming = {
        (one.owner, one.document_kind, one.document_id): ledger._rate(one.entry)
        for one in plan.books
    }
    going = {(one.owner, one.document_kind, one.document_id) for one in plan.outs}

    def rate(document: _Document, account: UUID, currency: str) -> Decimal:
        found = coming.get(document)
        if found is None and document not in going:
            found = ledger.booked_rate(db, tenant_id, *document, currency)
        if found is None and ledger.left_to_opening(
            db, tenant_id, document[0], document[2]
        ):
            found = ledger._opening_rate(db, tenant_id, account, currency)
        if found is None:
            raise _refuse(
                f"What it pays off, {document[1]} {document[2]}, is not in the books: "
                "book that first."
            )
        return found

    return rate


def _posted(plan: Plan) -> _Shown:
    db, tenant_id = plan.view.db, plan.view.tenant_id
    shown = _Shown(db, tenant_id, ledger._functional_currency(db, tenant_id), [])
    rates = _rates(plan)
    for out in plan.outs:
        for entry_id in (out.record_id, *out.differences):
            shown.reversed(entry_id, out.day)
    for one in plan.books:
        lines = with_accounts(
            db, tenant_id, one.owner, ledger.own_ledger().catalogues, one.entry.lines
        )
        shown.booked(
            f"Booked, {one.document_kind} dated {one.entry.day}",
            lines,
            one.entry.currency,
            ledger._rate(one.entry),
            one.posting_day,
        )
        shown.difference(
            "Currency difference",
            replace(one.entry, lines=lines),
            rates,
            one.posting_day,
        )
        if one.entry.undoes is not None:
            for entry in _differences(db, tenant_id, one.entry.undoes):
                shown.reversed(entry.id, one.posting_day)
        for again in one.redone:
            for entry_id in again.differences:
                shown.reversed(entry_id, again.day)
            shown.difference("Currency difference again", again.entry, rates, again.day)
    return shown


def _vat_moves(plan: Plan) -> list[tuple[str, ReceivedTotal, Decimal]]:
    found = []
    for row in plan.group:
        how = plan.asks[row.id]
        standing = plan.view.stands(row)[1]
        if how == totals_restore.OUT and standing:
            net = sum((-Decimal(f[8]) if f[6] else Decimal(f[8]) for f in standing), 0)
            found.append(("VAT taken out of the register", row, -Decimal(net)))
        elif how == totals_restore.BOOK and row.figures and not standing:
            found.append(("VAT into the register", row, vat_of(row)))
    return found


def shown(db: Session, tenant_id: UUID, line: RefusedBooking) -> Worked:
    """Every total of the group and every line that would be posted. Reads only."""
    plan = plan_of(db, tenant_id, line, lock=False)
    moved = _posted(plan)
    posted = moved.lines
    names = {
        row.id: f"{row.code} {row.name}"
        for row in db.execute(
            select(Account.id, Account.code, Account.name).where(
                Account.tenant_id == tenant_id,
                Account.id.in_({account for _, account, *_ in posted}),
            )
        )
    }
    said = totals_restore._said
    rows: list[tuple[str, ...]] = [
        (
            said(plan.view, row).capitalize(),
            {
                totals_restore.OUT: "goes out",
                totals_restore.BOOK: "comes in",
                "": "stays",
            }[plan.asks[row.id]],
            "",
            "",
            row.currency,
            row.rate,
            "",
        )
        for row in plan.group
    ]
    net: dict[tuple[str, str], Decimal] = {}
    for what, account, debit, credit, currency, rate, day in posted:
        name = names.get(account, str(account))
        net[name, currency] = net.get((name, currency), _ZERO) + debit - credit
        rows.append(
            (
                what,
                name,
                f"{debit:,.2f}",
                f"{credit:,.2f}",
                currency,
                f"{rate.normalize():f}",
                day.isoformat(),
            )
        )
    vat = _ZERO
    for what, row, amount in _vat_moves(plan):
        vat += amount
        rows.append(
            (what, _name(row), f"{amount:,.2f}", "", row.currency, "", str(row.day))
        )
    totals = [
        (f"{name}, {currency}", net[name, currency]) for name, currency in sorted(net)
    ]
    # two rates of one amount: 0.00 in its own currency, and the books move
    totals += sorted(
        (
            f"{names.get(account, str(account))}, in the books' currency "
            f"({moved.functional})",
            moved.books[account],
        )
        for account in moved.foreign
    )
    if vat or any(row.figures for row in plan.group):
        totals.append(("VAT in the register", vat))
    return Worked(
        columns=(
            "Total or entry",
            "Account",
            "Debit",
            "Credit",
            "Currency",
            "Rate",
            "Posting day",
        ),
        rows=tuple(rows),
        totals=tuple(totals),
        # other documents under the same number, day and amounts are another answer
        bound=tuple(
            sorted(
                {str(one.id) for row in plan.group for one in plan.view.same(row)}
                | {
                    str(entry_id)
                    for out in plan.outs
                    for entry_id in (out.record_id, *out.differences)
                }
            )
        ),
    )


# ── The press ────────────────────────────────────────────────────────────────


#: What its record page calls each of the two.
_BUTTONS: Final = {totals_restore.OUT: "take_out", totals_restore.BOOK: "book_again"}


def put_right(ctx: ListContext, line: RefusedBooking, button: str) -> None:
    """What was shown, for the whole group, in one save or not at all. The
    company's turn is held (``book_again.turn``)."""
    db, tenant_id = ctx.db, ctx.tenant_id
    ledger.person_only(db)
    line_id = line.id
    plan = plan_of(db, tenant_id, line)
    if button not in plan.asks.values():
        raise _refuse(
            "Nothing comes in here: press 'Take out'."
            if button == totals_restore.BOOK
            else "Nothing goes out here: press 'Book again'."
        )
    calls = plan.calls(line_id, ctx.key)
    if calls:
        lock_together(ctx, calls)
    # behind the locks, never unseen, and this button's own answer
    confirm_worked(_BUTTONS[button], str(line_id), needed=True)
    plan = plan_of(db, tenant_id, line)
    if [value for _, value, _ in plan.calls(line_id, ctx.key)] != [
        value for _, value, _ in calls
    ]:
        raise ConflictError(
            "The books changed while this was asked. Try again.", code="record_changed"
        )
    moved = [row for row in plan.group if plan.asks[row.id]]
    application = plan.view.application
    before = after_press.vat_of_days(totals_restore, db, tenant_id, application, moved)
    if calls:
        run_together(ctx, calls)
    for total in plan.nothing:
        commands._noted_as_nothing(ctx, total)
    for row in plan.group:
        if plan.asks[row.id] == totals_restore.OUT:
            _went(plan.view, row)
        elif plan.asks[row.id] == totals_restore.BOOK:
            _came(plan.view, row)
    db.flush()
    plan.view.forget()
    for row in plan.group:
        if not plan.view.asks(row):
            totals_restore._close(plan.view, row)
    totals_restore.relist(plan.view)
    # on what stands now, whatever the plan was made from (L2)
    if why := after_press.refused(
        totals_restore, db, tenant_id, application, moved, before
    ):
        raise _refuse(f"Nothing was done. {why}")
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="booking.totals_put_right",
        entity_type="refused_booking",
        entity_id=str(line_id),
        details={
            how: [
                totals_restore.named(row)
                for row in plan.group
                if plan.asks[row.id] == how
            ]
            for how in (totals_restore.OUT, totals_restore.BOOK)
        },
    )


def _went(view: totals_restore.View, row: ReceivedTotal) -> None:
    if view.stands(row)[1]:
        if why := take_out(view.db, view.tenant_id, row, datetime.now(UTC)):
            raise _refuse(
                f"Nothing was done: the VAT of {_name(row)} could not be taken out "
                f"of the register ({why})."
            )
    for one in view.same(row):
        one.entry_n, one.held = 0, ""
        one.vat_placed, one.vat_note = True, ""


def _came(view: totals_restore.View, row: ReceivedTotal) -> None:
    for one in view.same(row):
        one.held = ""
        if one.entry_n == 0:
            one.entry_n = None  # nothing to book: it has VAT only, or the rules say so
    if why := put_in(view.db, view.tenant_id, row, datetime.now(UTC)):
        raise _refuse(
            f"Nothing was done: {_name(row)} can't come in with its VAT ({why})."
        )


def in_doubt(
    db: Session, tenant_id: UUID, line: RefusedBooking, *, lock: bool = True
) -> bool:
    return totals_restore.of_line(db, tenant_id, line, lock=lock) is not None


def held_back(db: Session, tenant_id: UUID) -> set[tuple]:
    return totals_restore.held_back(db, tenant_id)


def not_taken(
    db: Session, tenant_id: UUID, line: RefusedBooking
) -> total_check.NotTaken | None:
    """The same question of a refused ``line``, asked of what its sender said."""
    for said in totals_restore.messages_of(db, tenant_id, line) or [_said_of(line)]:
        if kept := total_check.not_taken(db, tenant_id, said):
            return kept
    return None


def _said_of(line: RefusedBooking) -> DailyTotalSaid:
    """What is kept of a total whose message is not here any more."""
    entry = entry_from(line.entry or {})
    return DailyTotalSaid(
        number=int((line.entry or {})["total"]),
        owner=line.owner,
        day=entry.day,
        currency=entry.currency,
        rate=entry.rate,
        lines=tuple(
            SaidLine(
                account=str(one.account_id or f"{ROLE_PREFIX}{one.role}"),
                debit=one.debit,
                credit=one.credit,
                keys=one.keys,
                dimensioned=bool(one.dimensions),
                pays_off=None if one.settles is None else SaidDocument(*one.settles),
            )
            for one in entry.lines
        ),
        document=None,
        undoes=None if entry.undoes is None else SaidDocument(*entry.undoes),
        may_post_later=entry.may_post_later,
        unknown=(),
    )


def without_its_sale(db: Session, tenant_id: UUID, line: RefusedBooking) -> str:
    return totals_restore.sale_of_line(db, tenant_id, line)


def one_booked(db: Session, tenant_id: UUID, line: RefusedBooking) -> str:
    """Why the total of ``line``, just booked by itself, can't stay (L2)."""
    row = totals_restore.that_takes_back(db, tenant_id, line)
    return after_press.one_booked(totals_restore, db, tenant_id, row)


def refused_again(db: Session, tenant_id: UUID, line: RefusedBooking) -> None:
    """The month button or the job booked the total of ``line`` and undid it: N3b."""
    row = totals_restore.that_takes_back(db, tenant_id, line)
    totals_restore.list_never_sold(db, tenant_id, row)


def two_on_a_line(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return totals_restore.two_on_a_line(db, tenant_id)


def say(
    ctx: ListContext, line: RefusedBooking, counts: bool, why: str, which: str = ""
) -> list[str]:
    """A person's word; the totals it was given for. ``which``: the receipt, asked
    where the line stands for more than one total."""
    found = totals_restore.all_of_line(ctx.db, ctx.tenant_id, line)
    if found is None:
        raise _refuse("Look again: this total is not in doubt any more.")
    view, rows = found
    row = next((one for one in rows if str(one.id) == which), None)
    if row is None and (which or len(rows) > 1):
        names = "; ".join(totals_restore.total_name(view, one) for one in rows)
        raise _refuse(f"Choose which total of this line is meant: {names}.")
    row = row or rows[0]
    said = totals_restore.say(
        view, row, counts, why=why, by=ctx.actor_id, now=datetime.now(UTC)
    )
    return [totals_restore.named(one) for one in said]


DAILY_TOTALS: Final = FlowSpec(
    code="daily_totals",
    label=LocalizedText("accounting.flow.daily_totals", "Daily totals"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=refused_deliveries.TOTALS,
    source_application="",
    apply=take_total,
    record_kinds=(),
    names=refused_deliveries.total_called,
)

_VAT_JOB: Final = JobSpec(
    code="accounting.offer_total_vat",
    handler="dotmac_accounting.totals_flow:judge_job",
    plane="tenant",
    interval_seconds=900,
    description=(
        "Judge totals kept after a restore of a sender, and put VAT of daily "
        "totals in the register, where it is not yet."
    ),
    permissions=("accounting.total.book",),
)

_FIGURE_TITLE: Final = LocalizedText("accounting.settings_figures", "Control figures")
_FIGURE_PAGE: Final = SettingsPageSpec(
    code="accounting.control_figures",
    title=_FIGURE_TITLE,
    group="accounting",
    fields=(
        SettingsField(
            str(LATE_HOURS.domain),
            LATE_HOURS.key,
            "number",
            section="figures",
            checks=(),
        ),
        SettingsField(
            str(totals_restore.WAIT_DAYS.domain),
            totals_restore.WAIT_DAYS.key,
            "number",
            section="figures",
            checks=(),  # when a person is asked: nothing anybody pressed
        ),
        SettingsField(
            str(TOTAL_TAX_WORDS.domain),
            TOTAL_TAX_WORDS.key,
            "text",
            section="figures",
            checks=(),
        ),
    ),
    sections=(SettingsSection("figures", _FIGURE_TITLE),),
    read="accounting.settings.manage",
    manage="accounting.settings.manage",
)

module_with_totals: ModuleManifest = replace(
    module,
    dependencies=(*module.dependencies, "integration", "durable_timers"),
    works_with=(*module.works_with, "tax"),
    contributions=(
        *module.contributions,
        Contribution(FLOW_POINT, DAILY_TOTALS),
        Contribution(FLOW_POINT, CONTROL_FIGURES),
        # nothing of a period is filed while a total or its VAT is missing
        Contribution("tax.filing_blockers", FILING_CHECK),
        Contribution(OPEN_POINT, MONTH_ITEM),
        # the roles another application's totals name, without its module
        *(
            Contribution(BOOKS_POINT, Partner(f"received_{owner}", roles))
            for owner, roles in CATALOGUES.items()
        ),
    ),
    extension_points=(
        *module.extension_points,
        ExtensionPoint(
            VAT_REGISTER_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask(
                    "record",
                    when="save",
                    writes=True,
                    shown="asker:accounting.not_booked",
                ),
                # what stands of a total: in what a press shows, and in its line
                Ask(
                    "standing",
                    when="save",
                    shown="asker:accounting.journal_refused",
                ),
            ),
        ),
    ),
    jobs=(*module.jobs, _VAT_JOB),
    settings_pages=(*module.settings_pages, _FIGURE_PAGE),
    words=(*module.words, _FIGURE_TITLE),
    tasks=(
        *module.tasks,
        TaskSpec(
            code="book_daily_total",
            handler="dotmac_accounting.totals_flow:book_total",
            args_model=TotalArgs,
            safe_to_repeat=True,  # one booking for one total
            permissions=("accounting.total.book",),
            description="Book another application's daily total.",
        ),
    ),
)

__all__ = [
    "DAILY_TOTALS",
    "TotalArgs",
    "entry_of_total",
    "module_with_totals",
    "not_readable",
    "readable",
]
