"""Opening balances, year end and month-end revaluation, each with its steps.

A record is made as a draft, booked, and may be reversed. Booking works out its
journal from the ledger as it stands; nothing here is entered twice:

* an account's opening balance is taken once, against the opening account;
* a year is closed into retained earnings, and closed again after a reopened
  month only for the difference, because the first closing is in the figures;
* a month is revalued at its last day and taken back on the next.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import card_ledger_accounts, unrevalued_accounts
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.record_actions import Act, Step, actions_of
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, aliased, object_session

from dotmac_accounting import reports, service
from dotmac_accounting.contracts import (
    AccountClass,
    AccountingError,
    JournalKind,
    JournalStatus,
)
from dotmac_accounting.ledger import (
    _functional_currency,
    books_began,
    opening_balances_turn,
    said_day,
)
from dotmac_accounting.ledger_settings import (
    EXCHANGE_DIFFERENCE,
    OPENING_ACCOUNT,
    RETAINED_EARNINGS,
    REVALUED_ACCOUNTS,
)
from dotmac_accounting.manifest import module
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    OpeningLine,
    OpeningSet,
    OpeningWord,
    PeriodEvent,
    PostedLedgerDimension,
    PostedLedgerLine,
    RefusedBooking,
    Revaluation,
    RevaluationRate,
    YearClose,
)
from dotmac_accounting.own_journals import (
    named_account,
    setting,
    signed,
    take_back,
    write,
)

_WRITES = (
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    PostedLedgerLine,
    PostedLedgerDimension,
    FiscalPeriod,
    PeriodEvent,  # a booking may open its month (`commands._POSTING`)
)


def _db(record: Any) -> Session:
    db = object_session(record)
    assert db is not None
    return db


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _run(work: Any) -> Any:
    try:
        return work()
    except (AccountingError, ValueError) as exc:
        raise _blocked(str(exc)) from exc


def _months(db: Session, tenant_id: UUID, *days: date) -> Mapping[type, Iterable[UUID]]:
    return {
        FiscalPeriod: list(
            db.scalars(
                select(FiscalPeriod.id).where(
                    FiscalPeriod.tenant_id == tenant_id,
                    or_(
                        *(
                            (FiscalPeriod.start_date <= day)
                            & (FiscalPeriod.end_date >= day)
                            for day in days
                        )
                    ),
                )
            )
        )
    }


def _record(db: Session, model: Any, tenant_id: UUID, record_id: UUID) -> Any:
    found = db.get(model, record_id)
    if found is None or found.tenant_id != tenant_id:
        raise _blocked("There is no such record.")
    return found


# ── Opening balances ─────────────────────────────────────────────────────────


def opening_left(db: Session, tenant_id: UUID) -> Decimal | None:
    """What still stands on the opening account: nought once every account set
    is in and they agree. None: no opening account is chosen."""
    try:
        account = named_account(db, tenant_id, OPENING_ACCOUNT)
    except ValueError:
        return None
    found = db.execute(
        select(
            func.coalesce(func.sum(PostedLedgerLine.debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.credit), 0),
        ).where(
            PostedLedgerLine.tenant_id == tenant_id,
            PostedLedgerLine.account_id == account,
        )
    ).one()
    return Decimal(found[0]) - Decimal(found[1])


def _opening_targets(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    row = _record(db, OpeningSet, tenant_id, record_id)
    began = books_began(db, tenant_id)
    if began is not None and began.day == row.as_of:
        return _months(db, tenant_id, row.as_of)
    # the first set, or one of another day: nothing may be booked in or before
    # its month meanwhile
    return {
        FiscalPeriod: list(
            db.scalars(
                select(FiscalPeriod.id).where(
                    FiscalPeriod.tenant_id == tenant_id,
                    FiscalPeriod.start_date <= row.as_of,
                )
            )
        )
    }


def _alone(db: Session, tenant_id: UUID) -> None:
    if not opening_balances_turn(db, tenant_id, wait=False):
        raise _blocked(
            "What was kept, or a set of opening balances, is being booked just "
            "now: try again in a moment. Nothing was done."
        )


def _rests_on_the_day(db: Session, tenant_id: UUID) -> str:
    """Why the first day can't be moved any more; "" while nothing rests on it."""
    standing = db.scalar(
        select(OpeningSet.account_set)
        .where(OpeningSet.tenant_id == tenant_id, OpeningSet.status == "booked")
        .order_by(OpeningSet.account_set)
        .limit(1)
    )
    if standing is not None:
        return f'To move the day, take back every set first: "{standing}" stands.'
    mark = BookingOrderSent
    if (
        db.scalar(
            select(mark.id)
            .where(mark.tenant_id == tenant_id, mark.part.in_(("open", "oend", "odoc")))
            .limit(1)
        )
        is not None
    ):
        return (
            'The day stays: "Book what was kept" has left documents to the opening '
            "balances of that day."
        )
    word, later = OpeningWord, aliased(OpeningWord)
    said = db.scalar(
        select(word)
        .where(
            word.tenant_id == tenant_id,
            word.word == "said",
            ~exists().where(
                later.tenant_id == word.tenant_id,
                later.owner == word.owner,
                later.document_id == word.document_id,
                later.number > word.number,
            ),
        )
        .order_by(word.said_at)
        .limit(1)
    )
    if said is not None:
        return (
            f"The day stays: {said.owner} {said.document_kind} {said.document_id} was "
            "said to be in the opening balances of that day."
        )
    return ""


def _begins_here(db: Session, tenant_id: UUID, day: date) -> None:
    """The books begin once: every set is of one day, and it holds all that was
    before it, so no other entry stands on that day or earlier, nor waits after a
    refusal: it would be booked beside the balances. Another day only while nothing
    rests on the one before."""
    began = books_began(db, tenant_id)
    if began is not None:
        if day == began.day:
            return
        if why := _rests_on_the_day(db, tenant_id):
            raise _blocked(
                f"The books begin on {said_day(began.day + timedelta(days=1))}: "
                f"opening balances are those of {said_day(began.day)}. {why}"
            )
    entry = JournalEntry
    of_opening = (entry.source_owner == "accounting") & (
        entry.source_document_kind == "opening"
    )
    openings = select(entry.id).where(entry.tenant_id == tenant_id, of_opening)
    entered, posted = db.execute(
        select(
            func.min(entry.entry_date),
            func.min(entry.posting_date),
        ).where(
            entry.tenant_id == tenant_id,
            entry.status.in_((JournalStatus.POSTED, JournalStatus.REVERSED)),
            or_(entry.entry_date <= day, entry.posting_date <= day),
            # a set taken back, and its reversal, leave nothing
            ~of_opening,
            or_(
                entry.reverses_journal_id.is_(None),
                entry.reverses_journal_id.not_in(openings),
            ),
        )
    ).one()
    if entered is not None:
        first = min(entered, posted)
        raise _blocked(
            f"These books already hold entries from {said_day(first)} on. Give the "
            f"balances of the day before the first: {said_day(first - timedelta(1))}."
        )
    _nothing_waits(db, tenant_id, day)


def _nothing_waits(db: Session, tenant_id: UUID, day: date) -> None:
    waiting = RefusedBooking
    first = db.scalar(
        service.open_refusals(tenant_id)
        .where(waiting.day <= day)
        .order_by(waiting.day, waiting.owner, waiting.document_id)
        .limit(1)
    )
    if first is not None:
        kind = first.document_kind.replace("_", " ")
        raise _blocked(
            f"{first.owner} {kind} {first.document_id} of {said_day(first.day)} was "
            f"refused and still waits to be booked: {first.reason} Beside these "
            "balances it would count twice. Book it or take it back first, or give "
            f"the balances of the day before it: {said_day(first.day - timedelta(1))}."
        )


def _book_opening(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    db = _db(record)
    tenant = record.tenant_id
    _alone(db, tenant)
    _begins_here(db, tenant, record.as_of)
    lines = db.scalars(
        select(OpeningLine).where(
            OpeningLine.tenant_id == tenant, OpeningLine.set_id == record.id
        )
    ).all()
    if not lines:
        raise _blocked("Enter the balances first.")
    accounts = [line.account_id for line in lines]
    if len(set(accounts)) != len(accounts):
        raise _blocked("An account stands once in a set.")
    against = _run(lambda: named_account(db, tenant, OPENING_ACCOUNT))
    if against in accounts:
        raise _blocked("The opening account takes no opening balance of its own.")
    taken = db.scalar(
        select(Account.code)
        .join(OpeningLine, OpeningLine.account_id == Account.id)
        .join(OpeningSet, OpeningSet.id == OpeningLine.set_id)
        .where(
            OpeningSet.tenant_id == tenant,
            OpeningSet.status == "booked",
            OpeningSet.id != record.id,
            OpeningLine.account_id.in_(accounts),
        )
        .limit(1)
    )
    if taken is not None:
        raise _blocked(f"Account {taken} has its opening balance already.")
    rows = [(x.account_id, x.debit, x.credit) for x in lines]
    difference = sum((x.credit - x.debit for x in lines), Decimal(0))
    if difference:
        rows.append(signed(against, difference))
    _run(
        lambda: write(
            db,
            tenant,
            document_kind="opening",
            document_id=record.id,
            version="opening",
            kind=JournalKind.OPENING,
            day=record.as_of,
            currency=record.currency_code,
            rate=record.exchange_rate,
            rows=rows,
            description=f"Opening balances: {record.account_set}",
            actor_id=locked.actor_id,
            now=now,
        )
    )
    return ()


def _discard(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    return ()


def _reverse_opening(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    """On its own day only: its replacement is of that day too, so no balance
    stands twice, or not at all, on the days between."""
    _alone(_db(record), record.tenant_id)
    if value.day is not None and value.day != record.as_of:
        raise _blocked(
            "Opening balances are taken back on their own day: "
            f"{said_day(record.as_of)}."
        )
    _run(
        lambda: take_back(
            _db(record),
            record.tenant_id,
            document_kind="opening",
            document_id=record.id,
            day=record.as_of,
            reason=value.reason,
            actor_id=locked.actor_id,
            now=now,
        )
    )
    return ()


actions_of(
    OpeningSet,
    module=module,
    steps={
        "book": Step(writes=_WRITES, also=_opening_targets, rule=_book_opening),
        "discard": Step(rule=_discard),
        "reverse": Step(
            writes=_WRITES,
            also=_opening_targets,
            rule=_reverse_opening,
            person_only=True,
        ),
    },
)


# ── Year end ─────────────────────────────────────────────────────────────────


def _year_of(db: Session, record: Any) -> Any:
    return _record(db, FiscalYear, record.tenant_id, record.fiscal_year_id)


def _year_targets(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    row = _record(db, YearClose, tenant_id, record_id)
    year = _record(db, FiscalYear, tenant_id, row.fiscal_year_id)
    return _months(db, tenant_id, year.end_date)


def closing_rows(
    db: Session, tenant_id: UUID, year: Any, retained: UUID
) -> list[tuple[UUID, Decimal, Decimal]]:
    """What empties the year's revenue and expense into retained earnings,
    earlier closings counted: after one, only what has changed since."""
    totals = reports.account_totals(
        db, TenantScope(tenant_id), since=year.start_date, until=year.end_date
    )
    result = (AccountClass.REVENUE, AccountClass.EXPENSE)
    rows = [
        signed(total.account_id, -total.net)
        for total in totals
        if total.account_class in result and total.net
    ]
    rest = sum((credit - debit for _, debit, credit in rows), Decimal(0))
    if rest:
        rows.append(signed(retained, rest))
    return rows


def _book_close(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    db = _db(record)
    tenant = record.tenant_id
    year = _year_of(db, record)
    if opening_left(db, tenant):
        raise _blocked("The opening account is not at nought yet.")
    retained = _run(lambda: named_account(db, tenant, RETAINED_EARNINGS))
    rows = closing_rows(db, tenant, year, retained)
    if not rows:
        raise _blocked("There is nothing to close.")
    _run(
        lambda: write(
            db,
            tenant,
            document_kind="year_close",
            document_id=record.id,
            version="close",
            kind=JournalKind.CLOSING,
            day=year.end_date,
            currency=_functional_currency(db, tenant),
            rate=Decimal(1),
            rows=rows,
            description=f"Closing of {year.name}",
            actor_id=locked.actor_id,
            now=now,
        )
    )
    return ()


def _reverse_close(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    db = _db(record)
    year = _year_of(db, record)
    later = db.scalar(
        select(YearClose.id)
        .where(
            YearClose.tenant_id == record.tenant_id,
            YearClose.fiscal_year_id == record.fiscal_year_id,
            YearClose.status == "booked",
            YearClose.booked_at > record.booked_at,
        )
        .limit(1)
    )
    if later is not None:
        raise _blocked("Reverse the later closing first.")
    _run(
        lambda: take_back(
            db,
            record.tenant_id,
            document_kind="year_close",
            document_id=record.id,
            day=year.end_date,
            reason=value.reason,
            actor_id=locked.actor_id,
            now=now,
        )
    )
    return ()


def _booked_close(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    _book_close(locked, record, value, now)
    record.booked_at = now
    return ()


actions_of(
    YearClose,
    module=module,
    steps={
        "book": Step(
            writes=_WRITES, also=_year_targets, rule=_booked_close, person_only=True
        ),
        "discard": Step(rule=_discard),
        "reverse": Step(
            writes=_WRITES, also=_year_targets, rule=_reverse_close, person_only=True
        ),
    },
)


# ── Month-end revaluation ────────────────────────────────────────────────────


def _revaluation_targets(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    row = _record(db, Revaluation, tenant_id, record_id)
    return _months(db, tenant_id, row.as_of, row.as_of + timedelta(days=1))


def _revalued_accounts(db: Session, tenant_id: UUID) -> list[UUID]:
    said = setting(db, tenant_id, REVALUED_ACCOUNTS) or {}
    named = {str(item) for item in said.get("accounts", ())}
    # what is owed on a card in another currency moves with the rate too
    named |= set(card_ledger_accounts(db, tenant_id).values())
    never = unrevalued_accounts(db, tenant_id)
    return [
        account_id
        for account_id, is_cash in db.execute(
            select(Account.id, Account.is_cash).where(Account.tenant_id == tenant_id)
        )
        if (is_cash or str(account_id) in named) and str(account_id) not in never
    ]


def unmarked_foreign(
    db: Session, tenant_id: UUID, *, functional: str, last: date
) -> list[tuple[UUID, str, str, list[str]]]:
    """(id, code, name, currencies) of each asset or liability account that holds
    a balance in another currency on ``last`` and is neither revalued nor marked
    never, by a person or by the module that clears it. Nothing is worked out in
    company money."""
    said = setting(db, tenant_id, REVALUED_ACCOUNTS) or {}
    decided = {str(item) for item in said.get("never", ())}
    decided |= unrevalued_accounts(db, tenant_id)
    decided |= {str(item) for item in _revalued_accounts(db, tenant_id)}
    rows = db.execute(
        select(
            Account.id,
            Account.code,
            Account.name,
            PostedLedgerLine.currency_code,
            func.coalesce(func.sum(PostedLedgerLine.original_debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.original_credit), 0),
        )
        .join(
            PostedLedgerLine,
            (PostedLedgerLine.tenant_id == Account.tenant_id)
            & (PostedLedgerLine.account_id == Account.id),
        )
        .join(
            AccountCategory,
            (AccountCategory.tenant_id == Account.tenant_id)
            & (AccountCategory.id == Account.category_id),
        )
        .where(
            Account.tenant_id == tenant_id,
            AccountCategory.account_class.in_(
                (AccountClass.ASSET, AccountClass.LIABILITY)
            ),
            PostedLedgerLine.posting_date <= last,
            PostedLedgerLine.currency_code != functional,
        )
        .group_by(
            Account.id, Account.code, Account.name, PostedLedgerLine.currency_code
        )
        .order_by(Account.code, PostedLedgerLine.currency_code)
    )
    found: dict[UUID, tuple[UUID, str, str, list[str]]] = {}
    for account_id, code, name, currency, debit, credit in rows:
        if str(account_id) in decided or Decimal(debit) == Decimal(credit):
            continue
        entry = found.setdefault(account_id, (account_id, code, name, []))
        entry[3].append(currency)
    return list(found.values())


def differences(
    db: Session,
    tenant_id: UUID,
    *,
    as_of: date,
    rates: Mapping[str, Decimal],
    accounts: Sequence[UUID],
    places: int = 2,
) -> dict[str, list[tuple[UUID, Decimal]]]:
    """By currency, what each account must be moved by to stand at the rate:
    its foreign balance at the rate, less what it carries in company money."""
    found: dict[str, list[tuple[UUID, Decimal]]] = {}
    step = Decimal(1).scaleb(-places)
    for currency, rate in sorted(rates.items()):
        for account_id in accounts:
            mine = (
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.account_id == account_id,
                PostedLedgerLine.posting_date <= as_of,
            )
            foreign = db.execute(
                select(
                    func.coalesce(func.sum(PostedLedgerLine.original_debit), 0),
                    func.coalesce(func.sum(PostedLedgerLine.original_credit), 0),
                ).where(*mine, PostedLedgerLine.currency_code == currency)
            ).one()
            # its own lines, and what was booked to correct their value
            # (a reversal carries its original's lines under another source)
            corrections = select(
                JournalEntry.id, JournalEntry.reversal_journal_id
            ).where(
                JournalEntry.tenant_id == tenant_id,
                or_(
                    JournalEntry.source_version.in_(
                        (f"settles:{currency}", f"revalues:{currency}")
                    ),
                    # a difference made again after a word was taken back
                    JournalEntry.source_version.like(f"settles:{currency}:%"),
                ),
            )
            correcting = [
                journal_id
                for pair in db.execute(corrections)
                for journal_id in pair
                if journal_id is not None
            ]
            carried = db.execute(
                select(
                    func.coalesce(func.sum(PostedLedgerLine.debit), 0),
                    func.coalesce(func.sum(PostedLedgerLine.credit), 0),
                ).where(
                    *mine,
                    or_(
                        PostedLedgerLine.currency_code == currency,
                        PostedLedgerLine.journal_id.in_(correcting),
                    ),
                )
            ).one()
            balance = Decimal(foreign[0]) - Decimal(foreign[1])
            move = (balance * rate).quantize(step, ROUND_HALF_UP) - (
                Decimal(carried[0]) - Decimal(carried[1])
            )
            if move:
                found.setdefault(currency, []).append((account_id, move))
    return found


def _book_revaluation(locked: Any, record: Any, value: Act, now: datetime) -> Sequence:
    db = _db(record)
    tenant = record.tenant_id
    functional = _functional_currency(db, tenant)
    rates = {
        row.currency_code: row.rate
        for row in db.scalars(
            select(RevaluationRate).where(
                RevaluationRate.tenant_id == tenant,
                RevaluationRate.revaluation_id == record.id,
            )
        )
    }
    if not rates or functional in rates:
        raise _blocked("Give the closing rate of each foreign currency.")
    accounts = _revalued_accounts(db, tenant)
    foreign = db.scalars(
        select(PostedLedgerLine.currency_code)
        .where(
            PostedLedgerLine.tenant_id == tenant,
            PostedLedgerLine.account_id.in_(accounts),
            PostedLedgerLine.posting_date <= record.as_of,
            PostedLedgerLine.currency_code != functional,
        )
        .distinct()
    ).all()
    if missing := sorted(set(foreign) - set(rates)):
        raise _blocked(f"No rate for {', '.join(missing)}.")
    against = _run(lambda: named_account(db, tenant, EXCHANGE_DIFFERENCE))
    moves = differences(db, tenant, as_of=record.as_of, rates=rates, accounts=accounts)
    if not moves:
        raise _blocked("Nothing changes at these rates.")
    for currency, items in moves.items():
        rows = [signed(account_id, move) for account_id, move in items]
        total = sum((move for _, move in items), Decimal(0))
        if total:
            rows.append(signed(against, -total))
        back = [(account_id, credit, debit) for account_id, debit, credit in rows]
        for part, day, part_rows in (
            ("end", record.as_of, rows),
            ("back", record.as_of + timedelta(days=1), back),
        ):
            _run(
                lambda day=day, part=part, part_rows=part_rows, currency=currency: (
                    write(
                        db,
                        tenant,
                        document_kind=f"revaluation_{part}",
                        document_id=record.id,
                        version=f"revalues:{currency}",
                        kind=JournalKind.STANDARD,
                        day=day,
                        currency=functional,
                        rate=Decimal(1),
                        rows=part_rows,
                        description=f"Revaluation of {currency} at {record.as_of}",
                        actor_id=locked.actor_id,
                        now=now,
                    )
                )
            )
    return ()


def _reverse_revaluation(
    locked: Any, record: Any, value: Act, now: datetime
) -> Sequence:
    for part in ("end", "back"):
        _run(
            lambda part=part: take_back(
                _db(record),
                record.tenant_id,
                document_kind=f"revaluation_{part}",
                document_id=record.id,
                day=None,
                reason=value.reason,
                actor_id=locked.actor_id,
                now=now,
            )
        )
    return ()


actions_of(
    Revaluation,
    module=module,
    steps={
        "book": Step(writes=_WRITES, also=_revaluation_targets, rule=_book_revaluation),
        "discard": Step(rule=_discard),
        "reverse": Step(
            writes=_WRITES,
            also=_revaluation_targets,
            rule=_reverse_revaluation,
            person_only=True,
        ),
    },
)

__all__ = ["closing_rows", "differences", "opening_left", "unmarked_foreign"]
