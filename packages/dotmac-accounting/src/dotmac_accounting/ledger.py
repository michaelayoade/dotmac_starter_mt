"""The ledger other modules book through: `dotmac_kernel.booking.Ledger`.

A module never writes a journal. Its command declares a booking and the kernel
calls this ledger in the same save:

    Booking(kind="bill", entry=lambda locked, value, bill: Entry(
        day=bill.day, currency=bill.currency,
        lines=(Line(expense, debit=bill.total), Line(payable, credit=bill.total)),
    ))

The application connects it once, at start, with :func:`connect_ledger`.

* One entry per document. The same content again answers with the same entry;
  other content is refused, never counted as booked.
* Posting only into an open month. A reopened month takes nothing from here: it
  takes only the entries of that reopening.
* A reversal adds the exact opposite entry, pointing to the original, dated no
  earlier than it. A reversed document is made again, not booked again.
* The company's own currency, or another with the entry's rate. No rate means
  company currency only; the rate is part of the content.
* A refused booking that may wait is kept with what is not booked until it is
  booked or the document reversed.

Every refusal is a `LedgerRefusal`. Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import (
    audience_asking,
    person_asking,
    running_job,
)
from dotmac_kernel.booking import (
    BookedLine,
    Entry,
    KeptOrder,
    LedgerBalance,
    LedgerRefusal,
    Line,
    MonthRefused,
    Purpose,
    bank_ledger_account_refs,
    bind_ledger,
    bound_ledger,
    card_ledger_accounts,
    has_books,
    kept_lines,
    mark_sent,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import LOCK_WAIT_SECONDS
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.models import BookingOrder, BookingOrderSent
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve, resolve_strict
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import String, func, select
from sqlalchemy import cast as sql_cast
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from dotmac_accounting import used_accounts
from dotmac_accounting.contracts import (
    AccountClass,
    AccountingError,
    CreateJournal,
    InvalidPeriod,
    JournalKind,
    JournalLineInput,
    JournalStatus,
    PeriodStatus,
    ReverseJournal,
    SourceIdentity,
)
from dotmac_accounting.dimensions import values_for
from dotmac_accounting.ledger_settings import (
    EXCHANGE_DIFFERENCE,
    OPENING_ACCOUNT,
    RETAINED_EARNINGS,
    REVALUED_ACCOUNTS,
)
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    AccountingDimensionValue,
    FiscalPeriod,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    OpeningLine,
    OpeningSet,
    OpeningUse,
    PeriodEvent,
    PostedLedgerDimension,
    PostedLedgerLine,
    RefusedBooking,
    UnsettledPayment,
)
from dotmac_accounting.opening_marks import left_to_opening as left_to_opening
from dotmac_accounting.opening_marks import newest_word as newest_word
from dotmac_accounting.opening_marks import said_in_opening as said_in_opening
from dotmac_accounting.own_journals import named_account
from dotmac_accounting.posting_catalogue import (
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.posting_keys import idempotency_key, journal_number
from dotmac_accounting.posting_settings import (
    CLOSED_PERIOD_POLICY,
    FUNCTIONAL_CURRENCY,
    HOLD,
    one_currency,
    register_posting_settings,
)
from dotmac_accounting.refused_entry import as_now, kept_form
from dotmac_accounting.roles import keys_of, with_accounts
from dotmac_accounting.roles import unset_roles as roles_without_account
from dotmac_accounting.service import (
    BOOKED_LIKE,
    create_journal,
    open_refusals,
    post_journal,
    reopening_of,
    reverse_journal,
)
from dotmac_accounting.used_accounts import booked_entry as _booked_entry
from dotmac_accounting.used_accounts import purpose_of

NUMBER_PREFIX = "BK-"


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except InvalidPeriod as exc:
        raise MonthRefused(str(exc)) from exc
    except AccountingError as exc:
        raise LedgerRefusal(str(exc)) from exc


def given_rate(values: Mapping[str, object]) -> Decimal | None:
    """The rate a person typed on a form, or nothing."""
    typed = values.get("given_rate")
    return None if typed in (None, "") else Decimal(str(typed))


def _functional_currency(db: Session, tenant_id: UUID) -> str:
    own = resolve_strict(db, FUNCTIONAL_CURRENCY, scope=SettingScope.tenant(tenant_id))
    return one_currency(str(own or ""), company_currency(db, tenant_id))


def _lines(db: Session, tenant_id: UUID, entry: Entry) -> tuple[JournalLineInput, ...]:
    out = []
    for line in entry.lines:
        for dimension_id, value_id in line.dimensions:
            found = db.scalar(
                select(AccountingDimensionValue.dimension_id).where(
                    AccountingDimensionValue.tenant_id == tenant_id,
                    AccountingDimensionValue.id == value_id,
                )
            )
            if found != dimension_id:
                raise LedgerRefusal("A value does not belong to its dimension.")
        named = values_for(db, tenant_id, line.records)
        out.append(
            JournalLineInput(
                account_id=line.account_id,
                debit=line.debit,
                credit=line.credit,
                dimension_value_ids=tuple(
                    value for _, value in (*line.dimensions, *named)
                ),
            )
        )
    return tuple(out)


def _content(entry: Entry, rate: Decimal) -> str:
    """What the entry says, whatever the order of its lines."""

    def number(value: Decimal) -> str:
        return format(value.quantize(Decimal("0.000001")), "f")

    return fingerprint_of(
        {
            "day": entry.day.isoformat(),
            "currency": entry.currency,
            "rate": format(rate.quantize(Decimal("0.0000000001")), "f"),
            "lines": sorted(
                [
                    str(line.account_id or f"role:{line.role}:{keys_of(line)}")
                    + (":as_settled" if line.as_settled else ""),
                    number(line.debit),
                    number(line.credit),
                    sorted(str(value) for _, value in line.dimensions),
                    *([] if line.settles is None else [str(line.settles[2])]),
                    *sorted(str(record_id) for _, record_id in line.records),
                ]
                for line in entry.lines
            ),
        }
    )


def _rate(entry: Entry) -> Decimal:
    return Decimal(1) if entry.rate is None else entry.rate


def content_of(entry: Entry) -> str:
    """The fingerprint a booking of ``entry`` is kept under."""
    return _content(entry, _rate(entry))


def _settle(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> None:
    for row in db.scalars(
        open_refusals(tenant_id).where(
            RefusedBooking.owner == owner,
            RefusedBooking.document_kind == kind,
            RefusedBooking.document_id == str(document_id),
        )
    ):
        row.settled_at = datetime.now(UTC)
    db.flush()


def _month(db: Session, tenant_id: UUID, day: date) -> FiscalPeriod | None:
    return db.scalar(
        select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.start_date <= day,
            FiscalPeriod.end_date >= day,
            FiscalPeriod.is_adjustment.is_(False),
        )
    )


def staff_asking(db: Session) -> bool:
    """A signed-in member of staff, not a job and not a customer."""
    return running_job() is None and audience_asking(db) == STAFF


def opened_mark(db: Session, tenant_id: UUID, day: date) -> tuple[UUID | None, str]:
    """For a person who does it: the mark of the month of ``day`` where it is
    opened again, and what to keep of the opening."""
    period = _month(db, tenant_id, day)
    reopened = None if period is None else reopening_of(db, period)
    if period is None or reopened is None or not staff_asking(db):
        return None, ""
    return period.reopen_token, f"; reopening {reopened.id} by {reopened.actor_ref}"


def _reopened_for(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    posted: date,
) -> tuple[UUID | None, str]:
    """The mark of an opened month, for posting on ``posted`` what is dated
    ``day``. A member of staff takes it. Anything else takes it only for what
    was refused before this opening and so has waited for it: nothing slips
    into an old month by itself."""
    period = _month(db, tenant_id, posted)
    reopened = None if period is None else reopening_of(db, period)
    if period is None or reopened is None:
        return None, ""
    if not staff_asking(db):
        waited = db.scalar(
            open_refusals(tenant_id)
            .where(
                RefusedBooking.owner == owner,
                RefusedBooking.document_kind == kind,
                RefusedBooking.document_id == str(document_id),
                RefusedBooking.month_closed.is_(True),
                RefusedBooking.day == day,
                RefusedBooking.refused_at < reopened.occurred_at,
            )
            .with_only_columns(RefusedBooking.id)
        )
        if waited is None:
            return None, ""
    return period.reopen_token, f"; reopening {reopened.id} by {reopened.actor_ref}"


def _standing(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> list[JournalEntry]:
    """The entries of a document that are in the books and not reversed."""
    return list(
        db.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.source_owner == owner,
                JournalEntry.source_document_kind == kind,
                JournalEntry.source_document_id == str(document_id),
                JournalEntry.status == JournalStatus.POSTED,
                JournalEntry.kind != JournalKind.REVERSAL,
            )
            .order_by(JournalEntry.number)
        )
    )


def _one_side(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    of_the_amount: Any,
) -> str | None:
    """The one account the document's standing entry holds that line on."""
    entries = [e.id for e in _standing(db, tenant_id, owner, kind, document_id)]
    found = db.scalars(
        select(JournalLine.account_id)
        .where(
            JournalLine.tenant_id == tenant_id,
            JournalLine.journal_id.in_(entries),
            of_the_amount,
        )
        .distinct()
    ).all()
    return str(found[0]) if len(found) == 1 else None


def _note_unsettled(
    db: Session, tenant_id: UUID, entry: Entry, functional: str, journal_id: UUID
) -> None:
    """Foreign money paid off a receivable or payable with no document named:
    kept, so that the exceptions page says so. A document taken back paid
    nothing."""
    if entry.currency == functional or entry.undoes is not None:
        return
    amount = sum(
        (
            line.credit if line.role == "receivable" else line.debit
            for line in entry.lines
            if line.role in ("receivable", "payable") and line.settles is None
        ),
        Decimal(0),
    )
    if amount:
        db.add(
            UnsettledPayment(
                tenant_id=tenant_id,
                journal_id=journal_id,
                day=entry.day,
                amount=amount,
            )
        )
        db.flush()


def _settles_version(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    currency: str,
) -> str:
    """The version of a currency difference made now: with a number behind it
    where earlier ones are kept reversed."""
    prefix = f"settles:{currency}"
    made = len(
        list(
            db.scalars(
                select(JournalEntry.id).where(
                    JournalEntry.tenant_id == tenant_id,
                    JournalEntry.source_owner == owner,
                    JournalEntry.source_document_kind == kind,
                    JournalEntry.source_document_id == str(document_id),
                    JournalEntry.source_version.like(f"{prefix}%"),
                )
            )
        )
    )
    return f"{prefix}:{made + 1}" if made else prefix


def newest_booked(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> JournalEntry | None:
    """The newest entry this document was booked as, standing or not."""
    return _booked_entry(db, tenant_id, owner, kind, document_id)


def booked_turn(entry: JournalEntry) -> int:
    """The n of "book:n"."""
    return int(entry.source_version.split(":")[1])


def _exchange_difference(
    db: Session,
    tenant_id: UUID,
    entry: Entry,
    *,
    owner: str,
    kind: str,
    document_id: UUID,
    functional: str,
    day: date,
    actor_id: str,
    now: datetime,
    token: UUID | None,
    version: str | None = None,
    note_uses: bool = True,
) -> None:
    """A foreign document paid off at another rate: what its account keeps of
    the difference goes to currency gain and loss, in company money.
    ``version``: of an entry made again after a word was taken back."""
    if entry.currency == functional:
        return
    rows: list[JournalLineInput] = []
    total = Decimal(0)
    used: dict[tuple[str, UUID], int] = {}
    for line in entry.lines:
        if line.settles is None:
            continue
        booked_owner, booked_kind, booked_id = line.settles
        at = booked_rate(
            db, tenant_id, booked_owner, booked_kind, booked_id, entry.currency
        )
        if at is None:
            # the word can't be taken back under a payment that books on it
            opening_turn(db, tenant_id, booked_owner, booked_id)
            at = booked_rate(
                db, tenant_id, booked_owner, booked_kind, booked_id, entry.currency
            )
        if at is None and left_to_opening(db, tenant_id, booked_owner, booked_id):
            at = _put_back_rate(db, tenant_id, line, entry.currency)
            said = None
            if at is None:
                at = _opening_rate(db, tenant_id, line.account_id, entry.currency)
                said = said_in_opening(db, tenant_id, booked_owner, booked_id)
            if at is not None and said is not None:
                used[booked_owner, booked_id] = said.number
        if at is None:
            raise LedgerRefusal("The document paid off is not in the books.")
        move = ((line.debit - line.credit) * (at - _rate(entry))).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )
        if move:
            total += move
            rows.append(
                JournalLineInput(
                    account_id=line.account_id,
                    debit=max(move, Decimal(0)),
                    credit=max(-move, Decimal(0)),
                )
            )
    if note_uses:
        for (used_owner, used_id), number in used.items():
            held = db.scalar(
                select(OpeningUse.entry).where(
                    OpeningUse.tenant_id == tenant_id,
                    OpeningUse.owner == used_owner,
                    OpeningUse.document_id == str(used_id),
                    OpeningUse.word_number == number,
                    OpeningUse.payment_owner == owner,
                    OpeningUse.payment_kind == kind,
                    OpeningUse.payment_id == str(document_id),
                )
            )
            if held is not None:
                # booked again after a restore: the one row serves, unchanged
                if held != kept_form(entry):
                    raise ConflictError(
                        "This payment took the opening balance's rate with other "
                        "content. Say with 'Does it count?' that it does not, press "
                        "'Take out', take the word on the opening balance back and "
                        "say it again; then say that it counts and press 'Book "
                        "again'.",
                        code="blocked",
                    )
                continue
            db.add(
                OpeningUse(
                    tenant_id=tenant_id,
                    owner=used_owner,
                    document_id=str(used_id),
                    word_number=number,
                    payment_owner=owner,
                    payment_kind=kind,
                    payment_id=str(document_id),
                    entry=kept_form(entry),
                )
            )
        db.flush()
    if not rows:
        return
    if total:
        try:
            against = named_account(db, tenant_id, EXCHANGE_DIFFERENCE)
        except ValueError as exc:
            raise LedgerRefusal(str(exc)) from exc
        rows.append(
            JournalLineInput(
                account_id=against,
                debit=max(-total, Decimal(0)),
                credit=max(total, Decimal(0)),
            )
        )
    version = version or _settles_version(
        db, tenant_id, owner, kind, document_id, entry.currency
    )
    source = SourceIdentity(
        owner, kind, str(document_id), version, _content(entry, _rate(entry))
    )
    scope = TenantScope(tenant_id)
    journal = create_journal(
        db,
        scope=scope,
        command=CreateJournal(
            number=journal_number("FX-", source),
            kind=JournalKind.STANDARD,
            entry_date=day,
            posting_date=day,
            currency_code=functional,
            exchange_rate=Decimal(1),
            description=f"Currency difference: {owner} {kind} {document_id}",
            reference=f"{kind}:{document_id}",
            source=source,
            lines=tuple(rows),
        ),
        idempotency_key=idempotency_key(source, "create"),
        idempotency_expires_at=None,
        recorded_at=now,
    )
    post_journal(
        db,
        scope=scope,
        journal_id=journal.id,
        approval_reference=f"command:{owner}:{kind}"[:255],
        posted_by=actor_id,
        reopen_token=token,
        idempotency_key=idempotency_key(source, "post"),
        idempotency_expires_at=None,
        posted_at=now,
    )


def _used_by(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> set[tuple[str, UUID]]:
    """The opening documents this payment used."""
    rows = db.execute(
        select(OpeningUse.owner, OpeningUse.document_id).where(
            OpeningUse.tenant_id == tenant_id,
            OpeningUse.payment_owner == owner,
            OpeningUse.payment_kind == kind,
            OpeningUse.payment_id == str(document_id),
        )
    )
    return {(used_owner, UUID(used_id)) for used_owner, used_id in rows}


def _turns_first(
    db: Session, tenant_id: UUID, documents: Iterable[tuple[str, UUID]]
) -> None:
    """Each opening document's turn, in one order, before an account, a month or
    a journal is locked: a word taken back takes it first too (D-1318)."""
    for owner, document_id in sorted(set(documents), key=lambda x: (x[0], str(x[1]))):
        opening_turn(db, tenant_id, owner, document_id)


def _mark_taken_back(db: Session, tenant_id: UUID, entry: Entry) -> None:
    """A mark of its own (D-1254): the payment is taken back, whether or not a
    difference stands to be reversed. One row for each opening document the
    payment used, with ``word_number`` 0; words count from 1. Only added. Each
    document's turn is taken first, so a word of it taken back at the same
    moment is over or sees the mark (D-1296)."""
    assert entry.undoes is not None
    owner, kind, document_id = entry.undoes
    query = select(
        OpeningUse.owner, OpeningUse.document_id, OpeningUse.word_number
    ).where(
        OpeningUse.tenant_id == tenant_id,
        OpeningUse.payment_owner == owner,
        OpeningUse.payment_kind == kind,
        OpeningUse.payment_id == str(document_id),
    )
    for used_owner, used_id in sorted({(u, d) for u, d, _ in db.execute(query)}):
        opening_turn(db, tenant_id, used_owner, UUID(used_id))
    uses = db.execute(query).all()
    marked = {(used, one) for used, one, number in uses if number == 0}
    for used_owner, used_id in sorted({(u, d) for u, d, _ in uses} - marked):
        db.add(
            OpeningUse(
                tenant_id=tenant_id,
                owner=used_owner,
                document_id=used_id,
                word_number=0,
                payment_owner=owner,
                payment_kind=kind,
                payment_id=str(document_id),
                entry=kept_form(entry),
            )
        )
    db.flush()


def _take_back_difference(
    db: Session,
    tenant_id: UUID,
    entry: Entry,
    *,
    day: date,
    actor_id: str,
    now: datetime,
    token: UUID | None,
) -> None:
    """Reverses the very currency-difference journal booked beside the document
    another application takes back, never a figure worked out again (D-611)."""
    assert entry.undoes is not None
    owner, kind, document_id = entry.undoes
    _mark_taken_back(db, tenant_id, entry)
    for original in _standing(db, tenant_id, owner, kind, document_id):
        # "settles:CUR", or "settles:CUR:n" after it was made again
        if not original.source_version.startswith(f"settles:{entry.currency}"):
            continue
        reverse_journal(
            db,
            scope=TenantScope(tenant_id),
            command=ReverseJournal(
                journal_id=original.id,
                number=f"R-{original.number}"[:50],
                posting_date=day,
                reason="The document was taken back",
                approval_reference=f"command:{owner}:{kind}"[:255],
                reversed_by=actor_id,
                reopen_token=token,
            ),
            idempotency_key=f"reverse:{original.id}",
            idempotency_expires_at=None,
            reversed_at=now,
            from_document=True,
        )


def entries_of(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> list[JournalEntry]:
    """What stands of a document in the books."""
    return _standing(db, tenant_id, owner, kind, document_id)


def redo_difference(
    db: Session,
    tenant_id: UUID,
    payment: tuple[str, str, UUID],
    entry: Entry,
    differences: list[JournalEntry],
    *,
    day: date,
    reason: str,
    actor_id: str,
) -> list[str]:
    """Reverse a payment's currency difference and make it again as the books
    now stand. The payment's own entry stays. Returns what was reversed."""
    owner, kind, document_id = payment
    now = datetime.now(UTC)
    reversed_: list[str] = []
    for original in differences:
        with _refusals():
            reverse_journal(
                db,
                scope=TenantScope(tenant_id),
                command=ReverseJournal(
                    journal_id=original.id,
                    number=f"R-{original.number}"[:50],
                    posting_date=day,
                    reason=reason,
                    approval_reference=f"by {actor_id}"[:255],
                    reversed_by=actor_id,
                ),
                idempotency_key=f"reverse:{original.id}",
                idempotency_expires_at=None,
                reversed_at=now,
                from_document=True,
            )
        reversed_.append(original.number)
    with _refusals():
        _exchange_difference(
            db,
            tenant_id,
            entry,
            owner=owner,
            kind=kind,
            document_id=document_id,
            functional=_functional_currency(db, tenant_id),
            day=day,
            actor_id=actor_id,
            now=now,
            token=None,
            note_uses=False,
        )
    return reversed_


def _end_kept(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    reason: str,
    reversal: str | None,
) -> None:
    """An order kept before there was accounting ends with its document: it is
    never booked after it was taken back."""
    row = db.scalar(
        select(BookingOrder).where(
            BookingOrder.tenant_id == tenant_id,
            BookingOrder.owner == owner,
            BookingOrder.kind == kind,
            BookingOrder.document_id == document_id,
            BookingOrder.ended_on.is_(None),
        )
    )
    if row is None:
        return
    row.ended_on, row.ended_reason = day, reason
    db.flush()
    if reversal is not None:  # reversed here and now: nothing is left to send
        mark_sent(
            db,
            tenant_id,
            (KeptOrder(owner, row.id, kind, document_id, row.entry, "end", day),),
        )
        _mark_booked_here(db, tenant_id, owner, row.id)


def _mark_booked_here(
    db: Session, tenant_id: UUID, owner: str, document_id: UUID
) -> None:
    """That the document's booking is in these books (part ``here``), so that it
    is never sent to others once they are switched off or taken out."""
    mark = BookingOrderSent
    held = db.scalar(
        select(mark.id).where(
            mark.tenant_id == tenant_id,
            mark.owner == owner,
            mark.order_id == document_id,
            mark.part == "here",
        )
    )
    if held is None:
        # another save may have marked the document meanwhile
        try:
            with conflict_savepoint(db):
                db.add(
                    mark(
                        tenant_id=tenant_id,
                        owner=owner,
                        order_id=document_id,
                        part="here",
                    )
                )
                db.flush()
        except IntegrityError:
            pass


def opening_turn(db: Session, tenant_id: UUID, owner: str, document_id: UUID) -> None:
    """One at a time for one document: a payment that books on the word "in the
    opening balance", and that word taken back (D-1080). Held until the end of
    the transaction; nothing off PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        sql_text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"dotmac_accounting.opening_word:{tenant_id}:{owner}:{document_id}"},
    )


def restored_turn(db: Session, tenant_id: UUID, *, wait: bool = True) -> bool:
    """One at a time per company for what the daily totals after a restore turn
    on (MF01). ``wait`` False: a job, which skips and tries again."""
    return _company_turn(
        db,
        tenant_id,
        "restored_totals",
        "Restored daily totals are being decided just now: try again in a moment. "
        "Nothing was done.",
        wait,
    )


def opening_balances_turn(db: Session, tenant_id: UUID, *, wait: bool = True) -> bool:
    """One at a time per company: "Book what was kept", and a set of opening
    balances booked or taken back. ``wait`` False: whoever holds locks already."""
    return _company_turn(
        db,
        tenant_id,
        "kept_and_opening",
        "What was kept, or a set of opening balances, is being booked just now: "
        "try again in a moment. Nothing was done.",
        wait,
    )


def _company_turn(
    db: Session, tenant_id: UUID, name: str, refused: str, wait: bool
) -> bool:
    """Taken before every other lock, held until the end of the transaction. It
    runs outside a command's limits, so it sets the same wait limit itself.
    Nothing off PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    key = {"key": f"dotmac_accounting.{name}:{tenant_id}"}
    if not wait:
        return bool(
            db.scalar(
                sql_text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                key,
            )
        )
    put = sql_text("SELECT set_config('lock_timeout', :value, true)")
    before = db.scalar(sql_text("SELECT current_setting('lock_timeout')"))
    seconds = int(resolve(db, LOCK_WAIT_SECONDS, tenant_id=tenant_id))
    try:
        with db.begin_nested():
            db.execute(put, {"value": str(seconds * 1000)})
            db.execute(
                sql_text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                key,
            )
            db.execute(put, {"value": before})
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        raise ConflictError(refused, code="blocked") from exc
    return True


@dataclass(frozen=True, slots=True)
class Began:
    """These books begin the day after their opening balances."""

    #: The day of the balances.
    day: date
    #: When the first set of that day was booked. Also once it is taken back: its
    #: replacement has the same day, so the outcome never depends on which press
    #: came first. Another day only while nothing rests on this one
    #: (`closing._begins_here`).
    at: datetime


def books_began(db: Session, tenant_id: UUID) -> Began | None:
    """None while no set was ever booked: then the books hold only entries. The day
    of the newest set, from the oldest booking in the unbroken run of that day."""
    booked = db.execute(
        select(JournalEntry.entry_date, JournalEntry.posted_at)
        .where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == "accounting",
            JournalEntry.source_document_kind == "opening",
            JournalEntry.source_version == "opening",
            JournalEntry.posted_at.is_not(None),
        )
        .order_by(JournalEntry.posted_at.desc())
    ).all()
    if not booked:
        return None
    day, at = booked[0]
    for of_day, earlier in booked:
        if of_day != day:
            break
        at = earlier
    return Began(day, _utc(at))


def said_day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def before_the_books(db: Session, tenant_id: UUID, *days: date) -> str:
    """Why a journal of a person can't have one of these days: the opening balances
    hold it already, and it would count twice. "" where the books take them. Also
    while the set is taken back: its replacement has the same day. What the person
    can do differs per place, so each adds that itself."""
    began = books_began(db, tenant_id)
    if began is None or min(days) > began.day:
        return ""
    return (
        f"The books begin on {said_day(began.day + timedelta(days=1))}: what is dated "
        "before that is in the opening balances."
    )


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)  # SQLite


def _opening_had(
    began: Began | None, day: date, entered: datetime | None, what: str
) -> bool:
    if began is None or day > began.day:
        return False
    if entered is None:
        raise ConflictError(
            f"{what} doesn't say when it was entered, so nobody can tell whether "
            f"the opening balances of {began.day.isoformat()} hold it.",
            code="blocked",
        )
    return _utc(entered) < began.at


def opening_holds(began: Began | None, order: KeptOrder) -> bool:
    """Whether the opening balances hold what was kept: it is of their day or
    before, and it was there when the first set was booked. Never a taking back of
    an entry of these books."""
    if order.here and not order.opening:
        return False
    return _opening_had(
        began,
        date.fromisoformat(order.entry["day"]),
        order.entered_at,
        f"{order.owner} {order.kind} {order.document_id}",
    )


def opening_holds_end(began: Began | None, order: KeptOrder) -> bool:
    """The same of the taking back of an order the opening balances hold."""
    if order.ended_on is None:
        return False
    return _opening_had(
        began,
        order.ended_on,
        order.ended_at,
        f"The taking back of {order.owner} {order.kind} {order.document_id}",
    )


def booked_rate(
    db: Session,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    currency: str,
) -> Decimal | None:
    """The rate the document itself is booked at in these books."""
    return db.scalar(
        select(JournalEntry.exchange_rate).where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == owner,
            JournalEntry.source_document_kind == kind,
            JournalEntry.source_document_id == str(document_id),
            JournalEntry.source_version.like(BOOKED_LIKE),
            JournalEntry.status == JournalStatus.POSTED,
            JournalEntry.currency_code == currency,
        )
    )


def opening_day(
    db: Session, tenant_id: UUID, account_id: UUID, currency: str
) -> date | None:
    """The day of the opening balance `_opening_rate` takes its rate from."""
    return db.scalar(
        select(OpeningSet.as_of)
        .join(OpeningLine, OpeningLine.set_id == OpeningSet.id)
        .where(
            OpeningSet.tenant_id == tenant_id,
            OpeningSet.status == "booked",
            OpeningSet.currency_code == currency,
            OpeningLine.account_id == account_id,
        )
        .order_by(OpeningSet.as_of.desc())
        .limit(1)
    )


def _opening_rate(
    db: Session, tenant_id: UUID, account_id: UUID, currency: str
) -> Decimal | None:
    return db.scalar(
        select(OpeningSet.exchange_rate)
        .join(OpeningLine, OpeningLine.set_id == OpeningSet.id)
        .where(
            OpeningSet.tenant_id == tenant_id,
            OpeningSet.status == "booked",
            OpeningSet.currency_code == currency,
            OpeningLine.account_id == account_id,
        )
        .order_by(OpeningSet.as_of.desc())
        .limit(1)
    )


def _orders_that_pay(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID
) -> list[tuple[BookingOrder, tuple[Line, ...]]]:
    """The kept bookings that pay this document off, each with the lines that do."""
    rows = db.scalars(
        select(BookingOrder)
        .where(
            BookingOrder.tenant_id == tenant_id,
            sql_cast(BookingOrder.entry, String).contains(str(document_id)),
        )
        .order_by(BookingOrder.id)
    )
    found = []
    for row in rows:
        paying = tuple(
            line
            for line in kept_lines(row.entry)
            if line.settles == (owner, kind, document_id)
        )
        if paying:
            found.append((row, paying))
    return found


def _put_back_entry(
    db: Session, tenant_id: UUID, order: BookingOrder
) -> JournalEntry | None:
    """The entry that took ``order`` back out of the opening balance."""
    return db.scalar(
        select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == order.owner,
            JournalEntry.source_document_kind == f"{order.kind}_opening_back",
            JournalEntry.source_document_id == str(order.document_id),
            JournalEntry.status == JournalStatus.POSTED,
        )
    )


def _in_the_claim(
    db: Session, tenant_id: UUID, owner: str, kind: str, document_id: UUID, by: Line
) -> Decimal | None:
    """How much the kept document put on what ``by`` takes off. None: not known."""
    said = db.scalar(
        select(BookingOrder.entry).where(
            BookingOrder.tenant_id == tenant_id,
            BookingOrder.owner == owner,
            BookingOrder.kind == kind,
            BookingOrder.document_id == document_id,
        )
    )
    if said is None:
        return None
    amounts = [
        line.credit - line.debit
        for line in kept_lines(said)
        if (line.account_id, purpose_of(line)) == (by.account_id, purpose_of(by))
    ]
    return sum(amounts, Decimal(0)) if amounts else None


def _put_back_rate(
    db: Session, tenant_id: UUID, line: Line, currency: str
) -> Decimal | None:
    """The rate of the entry that put this very debt back: its payment was in the
    opening balance and was taken back after it. None where there was none: the
    debt itself is in that balance. Refused where part of it stands at another
    rate, or its taking back is not in the books yet."""
    assert line.settles is not None and line.account_id is not None
    owner, kind, document_id = line.settles
    said = f"{owner} {kind.replace('_', ' ')} {document_id}"
    began = books_began(db, tenant_id)
    back = open_yet = Decimal(0)
    rates: set[tuple[str, Decimal]] = set()
    of: Line | None = None
    for order, paying in _orders_that_pay(db, tenant_id, owner, kind, document_id):
        if not left_to_opening(db, tenant_id, order.owner, order.document_id):
            continue
        paid = sum((one.debit - one.credit for one in paying), Decimal(0))
        entry = _put_back_entry(db, tenant_id, order)
        if entry is not None:
            back += paid
            of = paying[0]
            rates.add((entry.currency_code, entry.exchange_rate))
        elif order.ended_on is None:
            open_yet -= paid
        elif not _opening_had(
            began,
            order.ended_on,
            order.updated_at,  # nothing writes it again once it has ended
            f"The taking back of {order.owner} {order.kind} {order.document_id}",
        ):
            # as the press will judge it, by its day and by when it was entered
            raise LedgerRefusal(
                f"An earlier payment of {said} was taken back, and that is not in "
                'the books yet. Press "Book what was kept" first.'
            )
    if of is None:
        return None
    whole = _in_the_claim(db, tenant_id, owner, kind, document_id, of)
    if whole is not None and whole + open_yet != back:
        opened = _opening_rate(db, tenant_id, line.account_id, currency)
        rates.add((currency, opened or Decimal(0)))
    if whole is None or len(rates) != 1:
        raise LedgerRefusal(
            f"What is owed on {said} stands in the books at more than one rate, or "
            "at one that can't be told, so its currency difference can't be booked."
        )
    (at_currency, rate) = rates.pop()
    if at_currency != currency:
        raise LedgerRefusal(f"What is owed on {said} was put back in {at_currency}.")
    return rate


def onto_the_opening(
    db: Session,
    tenant_id: UUID,
    lines: tuple[Line, ...],
    day: date | None = None,
) -> tuple[Line, ...] | None:
    """``lines`` that take back something in the opening balance, each on what
    that balance stood on: its own account where that had an opening balance or
    is one of the balance sheet, else (income or cost of before the books began)
    retained earnings, where those are by then; the opening account only where
    no retained earnings account is chosen. ``day``: the taken back item's, where it
    is known. None where nothing ties it to a booked opening balance."""
    try:
        against = named_account(db, tenant_id, OPENING_ACCOUNT)
    except ValueError:
        return None
    ids = [line.account_id for line in lines]
    wanted = [
        OpeningSet.tenant_id == tenant_id,
        OpeningSet.status == "booked",
        OpeningLine.account_id.in_(ids),
    ]
    if day is not None:
        wanted.append(OpeningSet.as_of >= day)
    opened = set(
        db.scalars(
            select(OpeningLine.account_id)
            .join(OpeningSet, OpeningSet.id == OpeningLine.set_id)
            .where(*wanted)
        )
    )
    if not opened:
        return None
    balance_sheet = set(
        db.scalars(
            select(Account.id)
            .join(AccountCategory, AccountCategory.id == Account.category_id)
            .where(
                Account.tenant_id == tenant_id,
                Account.id.in_(ids),
                AccountCategory.account_class.in_(
                    (AccountClass.ASSET, AccountClass.LIABILITY, AccountClass.EQUITY)
                ),
            )
        )
    )
    kept_as_is = opened | balance_sheet
    try:
        # the opening account must stay at nought, or the year can't be closed
        before = named_account(db, tenant_id, RETAINED_EARNINGS)
    except ValueError:
        before = against
    return tuple(
        replace(
            line,
            account_id=line.account_id if line.account_id in kept_as_is else before,
            settles=None,
            keys=(),
        )
        for line in lines
    )


def _moved(db: Session, tenant_id: UUID, day: date) -> date | None:
    """The first open month after ``day``, where ``day`` can't take a fact any
    more: its month is locked, which never opens, or closed and the company
    books on rather than wait (`closed_period_policy`)."""
    month = _month(db, tenant_id, day)
    if month is None or month.status not in (
        PeriodStatus.SOFT_CLOSED,
        PeriodStatus.LOCKED,
    ):
        return None
    if month.status == PeriodStatus.SOFT_CLOSED:
        policy = resolve_strict(
            db, CLOSED_PERIOD_POLICY, scope=SettingScope.tenant(tenant_id)
        )
        if policy == HOLD:
            return None
    return first_open_after(db, tenant_id, day)


def first_open_after(db: Session, tenant_id: UUID, day: date) -> date | None:
    """The first day of the first open month after ``day``."""
    return db.scalar(
        select(FiscalPeriod.start_date)
        .where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.status == PeriodStatus.OPEN,
            FiscalPeriod.is_adjustment.is_(False),
            FiscalPeriod.start_date > day,
        )
        .order_by(FiscalPeriod.start_date)
        .limit(1)
    )


def _write_booking(
    db: Session,
    catalogues: RoleCatalogueRegistry | None,
    *,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    entry: Entry,
    actor_id: str,
    posting_day: date | None,
    entry_n: int,
) -> str:
    """Posts the entry "book:n" of a document that has none standing."""
    rate = _rate(entry)
    fingerprint = _content(entry, rate)
    functional = _functional_currency(db, tenant_id)
    if not functional:
        raise LedgerRefusal("The company currency is not set.")
    if entry.currency == functional:
        if rate != 1:
            raise LedgerRefusal(f"{functional} is booked at the rate 1.")
    elif entry.rate is None or rate == 1:
        raise LedgerRefusal(f"A {entry.currency} entry needs its rate to {functional}.")
    lines = with_accounts(db, tenant_id, owner, catalogues, entry.lines)
    if not lines:
        # Tax due at once, moved onto itself: there is nothing to book.
        _settle(db, tenant_id, owner, kind, document_id)
        return "nothing to book"
    if entry.takes_back_opening:
        # not tied to a booked opening balance: booked as said, never refused
        lines = onto_the_opening(db, tenant_id, lines) or lines
    paid_off: set[tuple[str, UUID]] = set()
    if entry.currency != functional:
        for line in lines:
            if line.settles is None:
                continue
            of, what, one = line.settles
            if booked_rate(db, tenant_id, of, what, one, entry.currency) is None:
                paid_off.add((of, one))
    if entry.undoes is not None:
        paid_off |= _used_by(db, tenant_id, *entry.undoes)
    _turns_first(db, tenant_id, paid_off)
    now = datetime.now(UTC)
    scope = TenantScope(tenant_id)
    source = SourceIdentity(
        owner, kind, str(document_id), f"book:{entry_n}", fingerprint
    )
    posted = posting_day or entry.day
    token, reopening = _reopened_for(
        db, tenant_id, owner, kind, document_id, entry.day, posted
    )
    month = _month(db, tenant_id, posted)
    if month is not None and month.status == PeriodStatus.REOPENED and not token:
        raise MonthRefused(
            f"{month.name} was opened again for corrections by a person."
        )
    with _refusals():
        journal = create_journal(
            db,
            scope=scope,
            command=CreateJournal(
                number=journal_number(NUMBER_PREFIX, source),
                kind=JournalKind.STANDARD,
                entry_date=entry.day,
                posting_date=posting_day or entry.day,
                currency_code=entry.currency,
                exchange_rate=rate,
                description=f"{owner} {kind} {document_id}",
                reference=f"{kind}:{document_id}",
                source=source,
                lines=_lines(db, tenant_id, replace(entry, lines=lines)),
            ),
            idempotency_key=idempotency_key(source, "create"),
            idempotency_expires_at=None,
            recorded_at=now,
        )
        post_journal(
            db,
            scope=scope,
            journal_id=journal.id,
            approval_reference=f"command:{owner}:{kind}{reopening}"[:255],
            posted_by=actor_id,
            reopen_token=token,
            idempotency_key=idempotency_key(source, "post"),
            idempotency_expires_at=None,
            posted_at=now,
        )
    with _refusals():
        _exchange_difference(
            db,
            tenant_id,
            replace(entry, lines=lines),
            owner=owner,
            kind=kind,
            document_id=document_id,
            functional=functional,
            day=posting_day or entry.day,
            actor_id=actor_id,
            now=now,
            token=token,
        )
    if entry.undoes is not None and entry.currency != functional:
        with _refusals():
            _take_back_difference(
                db,
                tenant_id,
                entry,
                day=posting_day or entry.day,
                actor_id=actor_id,
                now=now,
                token=token,
            )
    _note_unsettled(db, tenant_id, entry, functional, journal.id)
    _settle(db, tenant_id, owner, kind, document_id)
    return journal.number


def person_only(db: Session) -> None:
    """For the buttons on a total after a restore: no job and no rule."""
    if person_asking(db) is None:
        raise ConflictError(
            "A total is taken out, booked again or said to count by a person only.",
            code="blocked",
        )


def book_total_again(
    db: Session,
    *,
    receipt: Any,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    entry: Entry,
    actor_id: str,
    posting_day: date | None = None,
) -> str:
    """For the command after a restore only, with the total's receipt locked:
    books a total that was taken out, under the number after the reversed one.
    Not on the ledger object, which other modules reach."""
    person_only(db)
    newest = _booked_entry(db, tenant_id, owner, kind, document_id)
    if newest is None:
        raise ConflictError(
            "Nothing of this document was booked: look again.", code="blocked"
        )
    turn = booked_turn(newest)
    if newest.status == JournalStatus.POSTED:
        same = newest.source_fingerprint == _content(entry, _rate(entry))
        if turn > 1 and same and receipt.entry_n == turn:
            return newest.number
        raise ConflictError(
            f"This document is at entry {newest.number}: look again.", code="blocked"
        )
    if newest.status != JournalStatus.REVERSED:
        raise ConflictError(
            f"Entry {newest.number} is not reversed: look again.", code="blocked"
        )
    ledger = own_ledger()
    number = _write_booking(
        db,
        ledger.catalogues,
        tenant_id=tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        entry=entry,
        actor_id=actor_id,
        posting_day=posting_day or ledger.books_on(db, tenant_id, entry),
        entry_n=turn + 1,
    )
    _mark_booked_here(db, tenant_id, owner, document_id)
    receipt.entry_n = turn + 1
    db.flush()
    return number


def take_out_total(
    db: Session,
    *,
    receipt: Any,
    tenant_id: UUID,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    reason: str,
    actor_id: str,
) -> str:
    """For the command after a restore only, with the total's receipt locked:
    reverses the total's own entry with its currency differences. The document
    is not taken back: what was kept for it stays."""
    person_only(db)
    _turns_first(db, tenant_id, _used_by(db, tenant_id, owner, kind, document_id))
    if not receipt.entry_n:
        # whose the standing entry is, is not known: it may be another total's
        raise ConflictError(
            "This total's receipt doesn't say which entry is its own, so nothing "
            "is taken out. A person has to look.",
            code="blocked",
        )
    standing = _standing(db, tenant_id, owner, kind, document_id)
    own = [one for one in standing if one.source_version.startswith("book:")]
    if not own or receipt.entry_n != booked_turn(own[0]):
        raise ConflictError(
            "This total's entry is not in the books any more: look again.",
            code="blocked",
        )
    differences = [one for one in standing if one.source_version.startswith("settles:")]
    token, reopening = opened_mark(db, tenant_id, day)
    first: str | None = None
    for original in (*own, *differences):
        with _refusals():
            reversal = reverse_journal(
                db,
                scope=TenantScope(tenant_id),
                command=ReverseJournal(
                    journal_id=original.id,
                    number=f"R-{original.number}"[:50],
                    posting_date=day,
                    reason=reason,
                    approval_reference=f"by {actor_id}{reopening}"[:255],
                    reversed_by=actor_id,
                    reopen_token=token,
                    # the sale's own day, as the entry it takes out: what the month
                    # is short of by entry day is the difference, not all of it
                    entry_date=original.entry_date,
                ),
                idempotency_key=f"reverse:{original.id}",
                idempotency_expires_at=None,
                reversed_at=datetime.now(UTC),
                from_document=True,
            )
        first = first or reversal.number
    receipt.entry_n = 0
    db.flush()
    return first


class AccountingLedger:
    """`dotmac_kernel.booking.Ledger` on this module's journals.

    ``catalogues`` are the roles of the modules whose lines name what they are
    for and not an account (`roles.with_accounts`)."""

    #: What a booking writes here, for the check made at start.
    writes = (
        JournalEntry,
        JournalLine,
        JournalLineDimension,
        PostedLedgerLine,
        PostedLedgerDimension,
        RefusedBooking,
        PeriodEvent,
        OpeningUse,
        UnsettledPayment,
    )

    #: Bound by composing, not by the application: composing again replaces it.
    composed = False

    def __init__(self, catalogues: RoleCatalogueRegistry | None = None) -> None:
        self.catalogues = catalogues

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
    ) -> str:
        """``posting_day``: where the entry's own day can't take it any more,
        the day it is posted; the entry keeps its own date."""
        if posting_day is None:
            posting_day = self.books_on(db, tenant_id, entry)
        number = self._book(
            db,
            tenant_id=tenant_id,
            owner=owner,
            kind=kind,
            document_id=document_id,
            entry=entry,
            actor_id=actor_id,
            posting_day=posting_day,
        )
        _mark_booked_here(db, tenant_id, owner, document_id)
        return number

    def _book(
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
    ) -> str:
        rate = _rate(entry)
        fingerprint = _content(entry, rate)
        # the newest entry, taken back or not: no booking here makes a second
        existing = _booked_entry(db, tenant_id, owner, kind, document_id)
        if existing is not None:
            if existing.status != JournalStatus.POSTED:
                raise LedgerRefusal(
                    f"Entry {existing.number} of this document was taken back. "
                    "Make the document again."
                )
            if existing.source_fingerprint != fingerprint:
                raise LedgerRefusal(
                    f"This document is booked as {existing.number} with other content."
                )
            _settle(db, tenant_id, owner, kind, document_id)
            return existing.number
        return _write_booking(
            db,
            self.catalogues,
            tenant_id=tenant_id,
            owner=owner,
            kind=kind,
            document_id=document_id,
            entry=entry,
            actor_id=actor_id,
            posting_day=posting_day,
            entry_n=1,
        )

    def posts_on(self, db: Session, tenant_id: UUID, day: date) -> date:
        """``day``, or where its month is closed, locked or opened again for a
        correction the first day of the first open month after it; ``day`` where
        there is none (refused). A member of staff keeps the day in an opened
        month: that is what it was opened for."""
        month = _month(db, tenant_id, day)
        if month is not None and month.status == PeriodStatus.REOPENED:
            if staff_asking(db):
                return day
        if month is None or month.status not in (
            PeriodStatus.SOFT_CLOSED,
            PeriodStatus.REOPENED,
            PeriodStatus.LOCKED,
        ):
            return day
        return first_open_after(db, tenant_id, day) or day

    def books_on(self, db: Session, tenant_id: UUID, entry: Entry) -> date | None:
        """The day ``entry`` is posted where that is not asked: a sale as
        `posts_on`; anything else dated in a locked month, or in a closed one
        where the company books such things on, the first open month. None: its
        own day."""
        if entry.may_post_later:
            return self.posts_on(db, tenant_id, entry.day)
        return _moved(db, tenant_id, entry.day)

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
        total: int | None = None,
    ) -> None:
        """``total``: the sender's number, where this is another app's total."""
        row = db.scalar(
            select(RefusedBooking).where(
                RefusedBooking.tenant_id == tenant_id,
                RefusedBooking.owner == owner,
                RefusedBooking.document_kind == kind,
                RefusedBooking.document_id == str(document_id),
            )
        )
        if row is None:
            row = RefusedBooking(
                tenant_id=tenant_id,
                owner=owner,
                document_kind=kind,
                document_id=str(document_id),
            )
            db.add(row)
        row.day = entry.day
        row.currency_code = entry.currency
        row.amount = sum((line.debit for line in entry.lines), Decimal(0))
        row.reason = reason
        row.actor_ref = actor_id[:255]
        row.refused_at = datetime.now(UTC)
        if row.settled_at is not None:
            row.month_closed = False
        row.settled_at = None
        row.entry = kept_form(entry, total)
        month = _month(db, tenant_id, entry.day)
        if month is not None and month.status in (
            PeriodStatus.SOFT_CLOSED,
            PeriodStatus.REOPENED,
        ):
            row.month_closed = True
        db.flush()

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
        # before what stands is read: a word taken back meanwhile is over, or
        # waits and finds this payment taken back
        _turns_first(db, tenant_id, _used_by(db, tenant_id, owner, kind, document_id))
        _settle(db, tenant_id, owner, kind, document_id)
        first: str | None = None
        posted = _moved(db, tenant_id, day) or day
        if posted != day:
            reason = f"{reason} (dated {day.isoformat()})"
        token, reopening = opened_mark(db, tenant_id, posted)
        for original in _standing(db, tenant_id, owner, kind, document_id):
            with _refusals():
                reversal = reverse_journal(
                    db,
                    scope=TenantScope(tenant_id),
                    command=ReverseJournal(
                        journal_id=original.id,
                        number=f"R-{original.number}"[:50],
                        posting_date=posted,
                        reason=reason,
                        approval_reference=f"command:{owner}:{kind}{reopening}"[:255],
                        reversed_by=actor_id,
                        reopen_token=token,
                    ),
                    idempotency_key=f"reverse:{original.id}",
                    idempotency_expires_at=None,
                    reversed_at=datetime.now(UTC),
                    from_document=True,
                )
            first = first or reversal.number
        _end_kept(db, tenant_id, owner, kind, document_id, day, reason, first)
        return first

    def booked(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
    ) -> str | None:
        found = _standing(db, tenant_id, owner, kind, document_id)
        return found[0].number if found else None

    def cash_accounts(
        self, db: Session, *, tenant_id: UUID, refs: Sequence[str]
    ) -> set[str]:
        """Those of ``refs`` that name an account marked as counting as cash."""
        ids: dict[UUID, str] = {}
        for ref in refs:
            try:
                ids[UUID(ref)] = ref
            except ValueError:
                continue
        found = db.scalars(
            select(Account.id).where(
                Account.tenant_id == tenant_id,
                Account.id.in_(ids),
                Account.is_cash.is_(True),
            )
        )
        return {ids[one] for one in found}

    def balance(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        ref: str,
        currency: str,
        as_of: date,
    ) -> LedgerBalance | None:
        """For the comparison with a bank or a provider. Reads only."""
        try:
            account_id = UUID(ref)
        except ValueError:
            return None
        line = PostedLedgerLine
        # a revaluation is in the company's currency and drops out by currency
        amount = func.coalesce(func.sum(line.original_debit - line.original_credit), 0)
        mine = (
            line.tenant_id == tenant_id,
            line.account_id == account_id,
            line.currency_code == currency,
        )
        held = db.scalar(select(amount).where(*mine, line.posting_date <= as_of))
        later = db.scalar(
            select(amount).where(
                *mine, line.entry_date <= as_of, line.posting_date > as_of
            )
        )
        not_booked, unnamed = Decimal(0), 0
        for row in db.scalars(
            open_refusals(tenant_id).where(
                RefusedBooking.currency_code == currency,
                RefusedBooking.day <= as_of,
            )
        ):
            found = None if row.entry is None else as_now(db, row)
            unknown = found is None
            for one in () if found is None else found.lines:
                named = one.account_id
                if named is None:
                    said = self.account_for(
                        db,
                        tenant_id=tenant_id,
                        owner=row.owner,
                        role=one.role,
                        keys=one.keys,
                    )
                    if said is None:
                        unknown = True
                        continue
                    named = UUID(said)
                if named == account_id:
                    not_booked += one.debit - one.credit
            unnamed += unknown
        return LedgerBalance(Decimal(held), Decimal(later), not_booked, unnamed)

    def debited(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        amount: Decimal,
    ) -> str | None:
        """See `booking.booked_debit_account`."""
        return _one_side(
            db, tenant_id, owner, kind, document_id, JournalLine.debit == amount
        )

    def credited(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        amount: Decimal,
    ) -> str | None:
        """See `booking.booked_credit_account`."""
        return _one_side(
            db, tenant_id, owner, kind, document_id, JournalLine.credit == amount
        )

    def accounts_used(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
        lines: Sequence[Line],
    ) -> dict[Purpose, UUID] | None:
        """See `booking.booked_accounts`."""
        held = self.catalogues
        catalogue = held.get(owner) if held and owner in held.owners() else None
        document = (owner, kind, document_id)
        return used_accounts.accounts_used(db, tenant_id, catalogue, document, lines)

    def account_for(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        role: str,
        keys: tuple[tuple[str, str], ...],
    ) -> str | None:
        asked = Line(role=role, debit=Decimal(1), credit=Decimal(0), keys=keys)
        try:
            found = with_accounts(db, tenant_id, owner, self.catalogues, (asked,))
        except LedgerRefusal:
            return None
        return str(found[0].account_id) if found and found[0].account_id else None

    def clearing_refusal(self, db: Session, *, tenant_id: UUID, ref: str) -> str | None:
        """Why this account can't be one a module clears by itself."""
        try:
            account_id = UUID(ref)
        except ValueError:
            return None
        account = db.scalar(
            select(Account).where(
                Account.tenant_id == tenant_id, Account.id == account_id
            )
        )
        if account is None:
            return None
        if account.currency_code:
            return f"takes only {account.currency_code}"
        if account.is_cash:
            return "counts as cash"
        said = resolve_strict(
            db, REVALUED_ACCOUNTS, scope=SettingScope.tenant(tenant_id)
        )
        if str(account_id) in {str(x) for x in (said or {}).get("accounts", ())}:
            return "is revalued at month end"
        if str(account_id) in card_ledger_accounts(db, tenant_id).values():
            return "is a card account's"
        if str(account_id) in bank_ledger_account_refs(db, tenant_id):
            return "is a bank account's"
        return None

    def account_used(self, db: Session, *, tenant_id: UUID, ref: str) -> bool:
        """A posted line, a journal's line (a draft's too) or an opening
        balance stands on this account."""
        try:
            account_id = UUID(ref)
        except ValueError:
            return False
        return any(
            db.scalar(
                select(model.id)
                .where(model.tenant_id == tenant_id, model.account_id == account_id)
                .limit(1)
            )
            is not None
            for model in (PostedLedgerLine, JournalLine, OpeningLine)
        )

    def account_name(self, db: Session, *, tenant_id: UUID, ref: str) -> str:
        try:
            account_id = UUID(ref)
        except ValueError:
            return ""
        found = db.execute(
            select(Account.code, Account.name).where(
                Account.tenant_id == tenant_id, Account.id == account_id
            )
        ).first()
        return "" if found is None else f"{found.code} {found.name}"

    def liability_accounts(
        self, db: Session, *, tenant_id: UUID, refs: Sequence[str]
    ) -> set[str]:
        """Those of ``refs`` that name a liability not marked as cash."""
        ids: dict[UUID, str] = {}
        for ref in refs:
            try:
                ids[UUID(ref)] = ref
            except ValueError:
                continue
        found = db.scalars(
            select(Account.id)
            .join(AccountCategory, AccountCategory.id == Account.category_id)
            .where(
                Account.tenant_id == tenant_id,
                Account.id.in_(ids),
                Account.is_cash.is_(False),
                AccountCategory.account_class == AccountClass.LIABILITY,
            )
        )
        return {ids[one] for one in found}

    def unset_roles(
        self, db: Session, *, tenant_id: UUID, owner: str, keys: Mapping[str, str]
    ) -> list[str]:
        """For a module's set-up page: the roles with no account yet."""
        return roles_without_account(db, tenant_id, owner, self.catalogues, keys)

    def lines_of(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        owner: str,
        kind: str,
        document_id: UUID,
    ) -> list[BookedLine]:
        """The lines that stand for a document, in the entry's currency."""
        rows = db.execute(
            select(
                Account,
                JournalEntry.currency_code,
                JournalEntry.entry_date,
                JournalLine,
            )
            .join(JournalLine, JournalLine.account_id == Account.id)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_id)
            .where(
                Account.tenant_id == tenant_id,
                JournalEntry.id.in_(
                    [e.id for e in _standing(db, tenant_id, owner, kind, document_id)]
                ),
            )
            .order_by(JournalEntry.number, JournalLine.line_number)
        )
        return [
            BookedLine(
                account.id,
                f"{account.code} {account.name}",
                "accounting.account.read",
                currency,
                line.debit,
                line.credit,
                cash=account.is_cash,
                day=day,
            )
            for account, currency, day, line in rows
        ]


#: The same object the kernel holds, unwrapped: for accounting alone.
_OWN: AccountingLedger | None = None


def connect_ledger(catalogues: RoleCatalogueRegistry | None = None) -> None:
    """For an application that gives its own catalogues."""
    global _OWN
    _OWN = AccountingLedger(catalogues)
    bind_ledger(_OWN)


def compose_ledger(entries: tuple[Any, ...]) -> None:
    """At composing (``BOOKS_POINT``): each composed module that books by role
    gives its catalogue, their posting settings are declared and the ledger is
    bound. A ledger the application bound itself stays."""
    global _OWN
    catalogues = RoleCatalogueRegistry()
    for item in entries:
        catalogues.register(RoleCatalogue.from_data(item.target()))
    register_posting_settings(catalogues.owners())
    if has_books() and not getattr(bound_ledger(), "composed", False):
        return
    _OWN = AccountingLedger(catalogues)
    _OWN.composed = True
    bind_ledger(_OWN)


def own_ledger() -> AccountingLedger:
    """For what moves no status and so needs no command: an entry that books
    nothing, and the note of what was not booked. The day that list is written
    by commands only ("road"), these places need one."""
    if _OWN is None:
        raise LedgerRefusal("No ledger is installed.")
    return _OWN


__all__ = ["AccountingLedger", "compose_ledger", "connect_ledger"]
