"""What another module's document was refused, sent to the books again.

By a person, one or a whole month, and by a job: a month opened, an account set
and a changed setting are all found by it, with nothing to hook into each. The
identity is the one of the first try, so nothing is booked twice. The day
follows the settings as they are now. A payment waiting for its invoice looks
again by itself and is left alone here."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.booking import Entry, bound_ledger
from dotmac_kernel.commands import Command, Key, lock_together, run_command
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.models import BookingOrder
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PeriodStatus
from dotmac_accounting.ledger import (
    _month,
    booked_rate,
    entries_of,
    left_to_opening,
    newest_word,
    opening_day,
    opening_turn,
    own_ledger,
    person_only,
    redo_difference,
    restored_turn,
)
from dotmac_accounting.models import (
    OpeningUse,
    OpeningWord,
    ReceivedTotal,
    RefusedBooking,
)
from dotmac_accounting.money_checks import KEPT_WHOLE, WAITS
from dotmac_accounting.refused_entry import as_now, entry_from
from dotmac_accounting.roles import with_accounts
from dotmac_accounting.service import open_refusals

if TYPE_CHECKING:  # the commands import the manifest, which imports this module
    from dotmac_accounting import commands

_LOG: Final = logging.getLogger(__name__)
#: What decides a daily total after a restore of its sender (MF01), said by
#: ``totals_flow``: it asks Integration, which this module loads without. Without
#: it no receipt names an application.
CLAIMS: Final[list[Any]] = []
_NOT_RESTORED: Final = (
    "Only a daily total that a restore of its sender put in doubt is decided here."
)
_NOT_KEPT: Final = (
    "This was refused before its content was kept: book it from the document."
)
_NO_TOTALS: Final = (
    "It is another application's daily total, and none is taken in here any more."
)


@dataclass(frozen=True, slots=True)
class _Try:
    """One refused booking as it would be tried now. ``call``: the command that
    books it; None where only a note is made."""

    row: RefusedBooking
    entry: Entry
    day: date | None
    call: tuple[Command, commands.KeptBooking, Key] | None = None


def _plan(
    ctx: ListContext, row: RefusedBooking, key: Key, *, by_job: bool
) -> _Try | str:
    """What to do with one, or why nothing can be done."""
    from dotmac_accounting import commands

    if row.reason.startswith(WAITS):
        return "It waits for what it pays off and looks again by itself."
    if row.entry is None:
        return _NOT_KEPT
    db, tenant_id = ctx.db, ctx.tenant_id
    standing = bound_ledger().booked(db, **_document(row))
    if standing is None and (kept := _not_taken(db, row)):
        return kept
    entry = as_now(db, row)
    day = None
    if row.entry["total"] is not None:
        day = commands._posting_day(db, tenant_id, entry.day, entry.may_post_later)
    else:
        day = own_ledger().books_on(db, tenant_id, entry)
    nothing = commands.books_nothing(
        db, tenant_id, commands.DailyTotal(row.owner, entry, tenant_id, 1)
    )
    if nothing or standing is not None:
        return _Try(row, entry, day)
    # its sale may have gone out since it was refused (D-2358)
    if row.entry["total"] is not None and CLAIMS:
        if why := CLAIMS[0].without_its_sale(db, tenant_id, row):
            return why
    # the command locks the months of both days; without one it says nothing
    if any(_month(db, tenant_id, one) is None for one in (entry.day, day) if one):
        return "There is no fiscal month for its day yet."
    value = commands.KeptBooking(
        row.owner, row.document_kind, UUID(row.document_id), entry, day
    )
    command = commands.AGAIN_BY_ITSELF if by_job else commands.AGAIN
    return _Try(row, entry, day, (command, value, key))


def _not_taken(db: Session, row: RefusedBooking) -> str:
    """Why another application's total is still not taken for what it says, asked of
    its message and before any account is looked up."""
    if row.entry is None or row.entry["total"] is None:
        return ""
    if not CLAIMS:
        return _NO_TOTALS
    kept = CLAIMS[0].not_taken(db, row.tenant_id, row)
    return "" if kept is None else f"{KEPT_WHOLE}{kept.why}"


def _document(row: RefusedBooking) -> dict[str, Any]:
    return {
        "tenant_id": row.tenant_id,
        "owner": row.owner,
        "kind": row.document_kind,
        "document_id": UUID(row.document_id),
    }


def _sent(ctx: ListContext, planned: _Try) -> str:
    """Book it. Returns why not, or "". Raises where it is booked and can't stay, so
    that who calls undoes it."""
    from dotmac_accounting import commands

    row, entry = planned.row, planned.entry
    total = row.entry["total"] if row.entry else None
    try:
        if planned.call is not None:
            run_command(ctx, *planned.call)
        elif total is not None and commands._noted_as_nothing(
            ctx, _total(row, entry, row.tenant_id, int(total))
        ):
            pass
        else:
            # nothing to book, or in the books by another road: the note goes
            own_ledger().book(
                ctx.db,
                **_document(row),
                entry=entry,
                actor_id=ctx.actor_id,
                posting_day=planned.day,
            )
    except ConflictError as refusal:
        return str(refusal)
    if planned.call is not None and total is not None and CLAIMS:
        if why := CLAIMS[0].one_booked(ctx.db, row.tenant_id, row):
            raise ConflictError(why, code="blocked")
    return ""


def _all(
    ctx: ListContext,
    rows: Sequence[RefusedBooking],
    key_of: Callable[[RefusedBooking], Key],
    *,
    by_job: bool,
) -> tuple[int, int]:
    """Every row that can be tried: all locks first, then one by one, each in a
    save of its own, so a faulty one takes no other with it. Those not booked
    keep their new reason. Returns (booked, waiting)."""
    planned: list[_Try] = []
    waiting = 0
    for row in rows:
        with _alone(ctx.db, row) as fault:
            found = _plan(ctx, row, key_of(row), by_job=by_job)
            if not isinstance(found, str) and found.call is not None:
                command, value, _ = found.call
                command.find(ctx.db, ctx.tenant_id, value)  # can it be locked
        if fault:
            found = fault[0]
        if isinstance(found, str):
            _keep_why(ctx.db, row, found)
            waiting += 1
        else:
            planned.append(found)
    lock_together(ctx, [one.call for one in planned if one.call is not None])
    for one in planned:
        why = ""
        with _alone(ctx.db, one.row) as fault:
            why = _sent(ctx, one)
        if why := fault[0] if fault else why:
            _keep_why(ctx.db, one.row, why)
            if CLAIMS and one.row.entry and one.row.entry["total"] is not None:
                CLAIMS[0].refused_again(ctx.db, ctx.tenant_id, one.row)
            waiting += 1
    return len(rows) - waiting, waiting


@contextmanager
def _alone(db: Session, row: RefusedBooking) -> Iterator[list[str]]:
    """What is done inside is saved by itself. A refusal or a fault undoes it
    and is said in the list; a fault is also logged."""
    said: list[str] = []
    try:
        with db.begin_nested():
            yield said
    except ConflictError as refusal:
        said.append(str(refusal))
    except Exception:
        _LOG.exception("booking %s again failed", row.id)
        said.append("Not booked because of a fault; the log says which.")


def _total(row: RefusedBooking, entry: Any, tenant_id: UUID, number: int) -> Any:
    from dotmac_accounting import commands

    # under the identity it was first refused with, whoever sent it
    return commands.DailyTotal(
        row.owner,
        entry,
        tenant_id,
        number,
        (row.document_kind, UUID(row.document_id)),
    )


def _keep_why(db: Session, row: RefusedBooking, why: str) -> None:
    """The new reason. When it was first refused stays: the age is counted from
    there, and it says whether it waited for an opening."""
    if row.reason.startswith(WAITS) or row.entry is None:
        return
    row.reason = why
    month = _month(db, row.tenant_id, row.day)
    if month is not None and month.status == PeriodStatus.SOFT_CLOSED:
        row.month_closed = True
    db.flush()


def _in_order(rows: Sequence[RefusedBooking]) -> list[RefusedBooking]:
    """By day; on one day what is paid off before what pays it."""

    def pays(row: RefusedBooking) -> bool:
        return any(x.get("settles") for x in (row.entry or {}).get("lines", ()))

    return sorted(rows, key=lambda row: (row.day, pays(row), str(row.id)))


def _open(db: Session, tenant_id: UUID, *where: Any) -> list[RefusedBooking]:
    return _in_order(list(db.scalars(open_refusals(tenant_id).where(*where))))


def turn(ctx: ListContext, record_id: str) -> None:
    """Before the pressed line is locked: see ``ledger.restored_turn``."""
    restored_turn(ctx.db, ctx.tenant_id)


def book_again(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """The button on one. A total in doubt after a restore: what was shown, for
    its whole group."""
    if (line := _restored(ctx.db, ctx.tenant_id, record_id)) is not None:
        CLAIMS[0].put_right(ctx, line, "book")
        return
    found = _press(ctx.db, ctx.tenant_id, record_id)
    confirm_worked()  # behind the lock
    planned = _plan(ctx, found, _key(found, ctx.key), by_job=False)
    why = planned if isinstance(planned, str) else _sent(ctx, planned)
    if why:
        raise ConflictError(why, code="blocked")


def book_again_shown(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    if (line := _restored(ctx.db, ctx.tenant_id, record_id, lock=False)) is not None:
        return CLAIMS[0].shown(ctx.db, ctx.tenant_id, line)
    row = _press(ctx.db, ctx.tenant_id, record_id)
    return Worked(
        columns=("Document", "Day", "Amount", "Currency"),
        rows=(
            (
                f"{row.owner} {row.document_kind} {row.document_id}",
                str(row.day),
                f"{row.amount:,.2f}",
                row.currency_code,
            ),
        ),
    )


def take_out(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """A total that doesn't count goes out, with what its group needs."""
    line = _restored(ctx.db, ctx.tenant_id, record_id)
    if line is None:
        raise ConflictError(_NOT_RESTORED, code="blocked")
    CLAIMS[0].put_right(ctx, line, "out")


def take_out_shown(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    line = _restored(ctx.db, ctx.tenant_id, record_id, lock=False)
    if line is None:
        raise ConflictError(_NOT_RESTORED, code="blocked")
    return CLAIMS[0].shown(ctx.db, ctx.tenant_id, line)


def which_total(ctx: ListContext) -> list[tuple[str, str]]:
    """The totals that share a line with another one, for the form of "Does it
    count?". The command takes only one of the pressed line's own."""
    return CLAIMS[0].two_on_a_line(ctx.db, ctx.tenant_id) if CLAIMS else []


def does_it_count(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """A person's word on a total after a restore, also on a closed line: that is
    the road back. Nothing is posted by it."""
    person_only(ctx.db)
    line = _restored(ctx.db, ctx.tenant_id, record_id)
    if line is None:
        raise ConflictError(_NOT_RESTORED, code="blocked")
    counts, why = values.get("counts"), str(values.get("why") or "").strip()
    if counts not in ("yes", "no") or not why:
        raise ConflictError("Answer yes or no, and say why.", code="blocked")
    which = str(values.get("which") or "")
    said = CLAIMS[0].say(ctx, line, counts == "yes", why, which)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="booking.total_counts",
        entity_type="refused_booking",
        entity_id=str(line.id),
        details={"totals": said, "counts": counts, "why": why},
    )
    ctx.db.flush()


def _restored(
    db: Session, tenant_id: UUID, record_id: str, *, lock: bool = True
) -> RefusedBooking | None:
    """The line, open or closed, where a restore put its total in doubt."""
    line = db.scalar(
        select(RefusedBooking).where(
            RefusedBooking.tenant_id == tenant_id,
            RefusedBooking.id == UUID(str(record_id)),
        )
    )
    if line is None or not CLAIMS:
        return None
    return line if CLAIMS[0].in_doubt(db, tenant_id, line, lock=lock) else None


def _press(db: Session, tenant_id: UUID, record_id: str) -> RefusedBooking:
    """The line a person pressed, still open."""
    found = _open(db, tenant_id, RefusedBooking.id == UUID(str(record_id)))
    if not found:
        raise NotFoundError("Nothing waits under this any more.")
    return found[0]


def _held_back(db: Session, tenant_id: UUID) -> set[tuple]:
    return CLAIMS[0].held_back(db, tenant_id) if CLAIMS else set()


def _one_by_one(
    db: Session,
    tenant_id: UUID,
    rows: Sequence[RefusedBooking],
    held: set[tuple] = frozenset(),
) -> list[RefusedBooking]:
    """Without the lines of totals after a restore, and without ``held``: a
    person presses each."""
    receipt = ReceivedTotal
    named = set(
        db.scalars(
            select(receipt.listed).where(
                receipt.tenant_id == tenant_id,
                receipt.listed.is_not(None),
            )
        )
    )
    return [
        row
        for row in rows
        if str(row.id) not in named
        and (not held or (row.owner, row.document_kind, row.document_id) not in held)
    ]


def book_month_again(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """The button on a month: all of it. Those that still can't be booked keep
    their new reason."""
    from dotmac_accounting.uses import _month as month_record

    restored_turn(ctx.db, ctx.tenant_id)  # held already by the button (``turn``)
    month = month_record(ctx, record_id)
    held = _held_back(ctx.db, ctx.tenant_id)
    rows = _open(
        ctx.db,
        ctx.tenant_id,
        RefusedBooking.day.between(month.start_date, month.end_date),
    )
    rows = _one_by_one(ctx.db, ctx.tenant_id, rows, held)
    if not rows:
        raise ConflictError("Nothing of this month waits.", code="blocked")
    _all(ctx, rows, lambda row: _key(row, ctx.key), by_job=False)


def paid_in_opening(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """D-610: a person says that the document a refused payment pays off stands
    in the opening balance. These books can't know it where it never came to
    them as a kept order. From then on the payment books against that balance,
    at its rate. D-1021: what can be seen to speak against it is refused."""
    db, tenant_id = ctx.db, ctx.tenant_id
    found = _open(db, tenant_id, RefusedBooking.id == UUID(str(record_id)))
    if not found:
        raise NotFoundError("Nothing waits under this any more.")
    row = found[0]
    if row.entry is None:
        raise ConflictError(_NOT_KEPT, code="blocked")
    typed, why = values.get("invoice_day"), str(values.get("why") or "").strip()
    if not typed or not why:
        raise ConflictError(
            "Give the invoice's date (the latest, if several) and say why.",
            code="blocked",
        )
    invoice_day = date.fromisoformat(str(typed))
    if kept := _not_taken(db, row):
        raise ConflictError(kept, code="blocked")
    entry = as_now(db, row)
    lines = with_accounts(
        db, tenant_id, row.owner, own_ledger().catalogues, entry.lines
    )
    missing: dict[tuple[str, str, UUID], set[UUID]] = {}
    for line in lines:
        if line.settles is None:
            continue
        owner, kind, document_id = line.settles
        if left_to_opening(db, tenant_id, owner, document_id) or (
            bound_ledger().booked(
                db,
                tenant_id=tenant_id,
                owner=owner,
                kind=kind,
                document_id=document_id,
            )
            is not None
        ):
            continue
        missing.setdefault(line.settles, set()).add(line.account_id)
    if not missing:
        raise ConflictError(
            "This pays off nothing that is missing from the books.", code="blocked"
        )
    for (owner, _kind, document_id), accounts in missing.items():
        _refuse_said(db, tenant_id, entry, invoice_day, owner, document_id, accounts)
    for owner, kind, document_id in sorted(missing, key=str):
        _say(
            ctx,
            newest_word(db, tenant_id, owner, document_id),
            word="said",
            owner=owner,
            document_kind=kind,
            document_id=str(document_id),
            invoice_day=invoice_day,
            currency_code=entry.currency,
            reason=why,
        )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="booking.said_in_opening",
        entity_type="refused_booking",
        entity_id=str(row.id),
        details={
            "documents": [f"{o} {d}" for o, _, d in sorted(missing, key=str)],
            "invoice_day": invoice_day.isoformat(),
            "why": why,
        },
    )
    # a payment that waits finds the word at its next look, by itself
    if row.reason.startswith(WAITS):
        return
    # one in doubt after a restore is booked by its own press, once it was shown
    if _restored(db, tenant_id, record_id) is None:
        book_again(ctx, record_id, values)


def _refuse_said(
    db: Session,
    tenant_id: UUID,
    entry: Entry,
    invoice_day: date,
    owner: str,
    document_id: UUID,
    accounts: set[UUID],
) -> None:
    """What these books can see against "it is in the opening balance"."""
    listed = db.scalar(
        select(RefusedBooking.id)
        .where(
            RefusedBooking.tenant_id == tenant_id,
            RefusedBooking.owner == owner,
            RefusedBooking.document_id == str(document_id),
        )
        .limit(1)
    )
    if listed is not None:
        raise ConflictError(
            "The invoice came to these books by itself and is, or was, on "
            '"Not booked yet". Book it there.',
            code="blocked",
        )
    held = db.scalar(
        select(BookingOrder.id)
        .where(
            BookingOrder.tenant_id == tenant_id,
            BookingOrder.owner == owner,
            BookingOrder.document_id == document_id,
        )
        .limit(1)
    )
    if held is not None:
        raise ConflictError(
            "The invoice was kept here to be booked. Book it with "
            '"Book what was kept" on its month.',
            code="blocked",
        )
    for account_id in accounts:
        opened = opening_day(db, tenant_id, account_id, entry.currency)
        if opened is None:
            raise ConflictError(
                f"No booked opening balance in {entry.currency} holds the account "
                "this payment pays off. Book that opening first, or book the "
                "invoice.",
                code="blocked",
            )
        if entry.day <= opened:
            raise ConflictError(
                f"This payment is dated {entry.day}, not after the opening day "
                f"{opened}: the opening balance holds it already and booking it "
                "would count it twice. Check the payment's date where it was "
                "recorded.",
                code="blocked",
            )
        if invoice_day > opened:
            raise ConflictError(
                f"An invoice dated {invoice_day} is after the opening day {opened}, "
                "so it is not in that balance. Book the invoice.",
                code="blocked",
            )


def _say(ctx: ListContext, last: OpeningWord | None, **said: Any) -> None:
    """One more word on a document; two at once: the second is refused."""
    try:
        with conflict_savepoint(ctx.db):
            ctx.db.add(
                OpeningWord(
                    tenant_id=ctx.tenant_id,
                    number=1 if last is None else last.number + 1,
                    actor_ref=ctx.actor_id[:255],
                    said_at=datetime.now(UTC),
                    **said,
                )
            )
            ctx.db.flush()
    except IntegrityError as exc:
        raise ConflictError(
            "Somebody else has just said something of this document. Look again.",
            code="blocked",
        ) from exc


def _taken_back_elsewhere(db: Session, tenant_id: UUID, use: OpeningUse) -> bool:
    """Whether another application has taken the use's payment back: the ledger
    marked it then (word 0, D-1254), whether or not a difference stood."""
    mark = db.scalar(
        select(OpeningUse.id)
        .where(
            OpeningUse.tenant_id == tenant_id,
            OpeningUse.payment_owner == use.payment_owner,
            OpeningUse.payment_kind == use.payment_kind,
            OpeningUse.payment_id == use.payment_id,
            OpeningUse.word_number == 0,
        )
        .limit(1)
    )
    return mark is not None


def take_back_opening_word(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """D-1021: the word was wrong. A payment not booked yet: the word ends. A
    payment booked at the opening's rate keeps its own entry; once the invoice
    is booked, only the currency difference is reversed and made again at the
    invoice's rate, on the first open day."""
    from dotmac_accounting import commands

    db, tenant_id = ctx.db, ctx.tenant_id
    row = db.scalar(
        select(OpeningWord).where(
            OpeningWord.tenant_id == tenant_id, OpeningWord.id == UUID(str(record_id))
        )
    )
    if row is None:
        raise NotFoundError("There is no such word.")
    why = str(values.get("why") or "").strip()
    if not why:
        raise ConflictError("Say why it is taken back.", code="blocked")
    document_id = UUID(row.document_id)
    opening_turn(db, tenant_id, row.owner, document_id)
    last = newest_word(db, tenant_id, row.owner, document_id)
    if last is None or last.id != row.id or row.word != "said":
        raise ConflictError("This was taken back already.", code="blocked")
    booked: list[tuple[OpeningUse, Entry, list[Any], date]] = []
    for use in db.scalars(
        select(OpeningUse).where(
            OpeningUse.tenant_id == tenant_id,
            OpeningUse.owner == row.owner,
            OpeningUse.document_id == row.document_id,
            OpeningUse.word_number == row.number,
        )
    ):
        standing = entries_of(
            db,
            tenant_id,
            use.payment_owner,
            use.payment_kind,
            UUID(use.payment_id),
        )
        if not standing:
            continue  # the payment was taken back, its difference with it
        rate = booked_rate(
            db,
            tenant_id,
            row.owner,
            row.document_kind,
            document_id,
            row.currency_code,
        )
        if rate is None:
            raise ConflictError(
                "A payment is booked against this word. Book the invoice first, "
                "then take the word back.",
                code="blocked",
            )
        if _taken_back_elsewhere(db, tenant_id, use):
            # another document took the payment back, its difference with it (D-611)
            continue
        entry = entry_from(use.entry)
        differences = [x for x in standing if x.source_version.startswith("settles:")]
        since = max((x.posting_date for x in differences), default=entry.day)
        on = commands.open_day(db, tenant_id, since)
        if on is None:
            raise ConflictError(
                f"No month from {since} takes entries. Open one, then take it back.",
                code="blocked",
            )
        booked.append((use, entry, differences, on))
    _say(
        ctx,
        last,
        word="taken back",
        owner=row.owner,
        document_kind=row.document_kind,
        document_id=row.document_id,
        invoice_day=row.invoice_day,
        currency_code=row.currency_code,
        reason=why,
    )
    made: list[str] = []
    for use, entry, differences, on in booked:
        made += redo_difference(
            db,
            tenant_id,
            (use.payment_owner, use.payment_kind, UUID(use.payment_id)),
            entry,
            differences,
            day=on,
            reason=why,
            actor_id=ctx.actor_id,
        )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="booking.opening_word_taken_back",
        entity_type="opening_word",
        entity_id=str(row.id),
        details={
            "document": f"{row.owner} {row.document_id}",
            "why": why,
            "reversed": made,
        },
    )


def _key(row: RefusedBooking, said: str) -> Key:
    return Key("form", f"again:{row.id}:{said}"[:200])


def book_again_job(session: Session, scope: Any, run_context: Any) -> Any:
    from dotmac_accounting.posting_jobs import _outcome

    job = running_job()
    now = datetime.now(UTC)
    ctx = ListContext(session, scope.tenant_id, None, job or "", now, audience=STAFF)
    if not restored_turn(session, scope.tenant_id, wait=False):
        return _outcome(run_context, "a press is deciding restored totals", {})
    held = _held_back(session, scope.tenant_id)
    rows = [
        row
        for row in _open(session, scope.tenant_id)
        if row.entry is not None and not row.reason.startswith((WAITS, KEPT_WHOLE))
    ]
    booked, waiting = _all(
        ctx,
        _one_by_one(session, scope.tenant_id, rows, held),
        lambda row: Key("job", f"again:{row.id}:{now.isoformat()}"),
        by_job=True,
    )
    return _outcome(
        run_context,
        f"booked {booked}, waiting {waiting}",
        {"booked": booked, "waiting": waiting},
    )
