"""Entries that come again: each time a draft a person still sends in."""

from __future__ import annotations

import calendar
import hashlib
import sys
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.rates import day_rate
from dotmac_kernel.records import Entry
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting import notices, service
from dotmac_accounting.contracts import AccountingError, JournalKind, JournalStatus
from dotmac_accounting.ledger import _functional_currency, before_the_books
from dotmac_accounting.models import (
    Account,
    JournalEntry,
    JournalLine,
    JournalLineDimension,
    JournalRepeat,
    PeriodStatus,
)
from dotmac_accounting.module_accounts import hand_refusal

MONTHS: Final = {"month": 1, "quarter": 3, "year": 12}
_HEAD: Final = ("currency_code", "exchange_rate", "description", "reference")
_TOTALS: Final = (
    "total_debit",
    "total_credit",
    "total_debit_functional",
    "total_credit_functional",
)
_LINE: Final = (
    "line_number",
    "account_id",
    "description",
    "debit",
    "credit",
    "debit_functional",
    "credit_functional",
)


def occurrence(first: date, every: str, number: int) -> date:
    """The ``number``-th time after ``first``, on its day where the month has it."""
    months = first.year * 12 + first.month - 1 + MONTHS[every] * number
    year, month = months // 12, months % 12 + 1
    return date(year, month, min(first.day, calendar.monthrange(year, month)[1]))


def _said_day(value: Any) -> date | None:
    if value in (None, ""):
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def repeat(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    """Make this hand journal come again."""
    journal = ctx.db.get(JournalEntry, UUID(str(record_id)))
    if journal is None or journal.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such journal.")
    if journal.source_owner != "accounting" or journal.reverses_journal_id:
        raise ConflictError("Only a journal made by hand repeats.", code="blocked")
    _takes_entries(ctx.db, journal)
    every = str(values.get("every") or "")
    if every not in MONTHS:
        raise ConflictError("Say how often.", code="blocked")
    until = _said_day(values.get("until"))
    held = ctx.db.scalar(
        select(JournalRepeat).where(
            JournalRepeat.tenant_id == ctx.tenant_id,
            JournalRepeat.journal_id == journal.id,
        )
    )
    if held is not None and not held.stopped:
        raise ConflictError("It already repeats.", code="blocked")
    if held is None:
        held = JournalRepeat(
            id=uuid4(), tenant_id=ctx.tenant_id, journal_id=journal.id, made=0
        )
        ctx.db.add(held)
    first = journal.posting_date
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    number = 1
    while occurrence(first, every, number) < today or _made(
        ctx.db, journal, occurrence(first, every, number)
    ):
        # nothing is made for times already past, nor a second time for one
        number += 1
    held.title, held.every, held.first_on = journal.number, every, first
    held.next_on = occurrence(first, every, number)
    held.until_on, held.stopped, held.set_by = until, False, ctx.actor_id
    ctx.db.flush()


def _number(journal: Any, day: date) -> str:
    return f"{journal.number[:40]}-{day:%Y%m%d}"


def _made(db: Session, journal: Any, day: date) -> bool:
    return (
        db.scalar(
            select(JournalEntry.id).where(
                JournalEntry.tenant_id == journal.tenant_id,
                JournalEntry.number == _number(journal, day),
            )
        )
        is not None
    )


def _takes_entries(db: Session, journal: Any) -> None:
    """Refused, with the reason, where no draft of it could be made."""
    accounts = list(
        db.scalars(
            select(JournalLine.account_id).where(
                JournalLine.tenant_id == journal.tenant_id,
                JournalLine.journal_id == journal.id,
            )
        )
    )
    retired = db.execute(
        select(Account.code, Account.name).where(
            Account.tenant_id == journal.tenant_id,
            Account.id.in_(accounts),
            Account.is_active.is_(False),
        )
    ).first()
    if retired is not None:
        raise ConflictError(
            f"Account {retired.code} {retired.name} is retired: activate it first.",
            code="blocked",
        )
    refused = hand_refusal(db, journal.tenant_id, accounts, journal.reference)
    if refused:
        raise ConflictError(refused, code="blocked")


def missed(db: Session, held: Any, today: date) -> list[date]:
    """The days that passed while it was stopped and have no draft."""
    journal = db.get(JournalEntry, held.journal_id)
    found: list[date] = []
    number, day = 1, occurrence(held.first_on, held.every, 1)
    while day < today and (held.until_on is None or day <= held.until_on):
        if day >= held.next_on and not _made(db, journal, day):
            found.append(day)
        number += 1
        day = occurrence(held.first_on, held.every, number)
    return found


def missed_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Stopped: the days not made. Running: the days waiting, and why."""
    held = ctx.db.get(JournalRepeat, UUID(str(record_id)))
    if held is None or held.tenant_id != ctx.tenant_id:
        return []
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if held.stopped:
        said = [(day, "not made") for day in missed(ctx.db, held, today)]
    else:
        journal = ctx.db.get(JournalEntry, held.journal_id)
        said = [
            (day, why)
            for day in _due(held, today)
            if not _made(ctx.db, journal, day) and (why := why_waits(ctx.db, held, day))
        ]
    return [
        Entry(day.isoformat(), ctx.now, "", f"{day.isoformat()}: {why}")
        for day, why in said[offset : offset + limit]
    ]


def resume(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    """Start a stopped one again, as often and until when it was set."""
    held = ctx.db.get(JournalRepeat, UUID(str(record_id)))
    if held is None or held.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such repeating entry.")
    if not held.stopped:
        raise ConflictError("It is running.", code="blocked")
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    make = values.get("missed") == "make"
    days = missed(ctx.db, held, today) if make else []
    if not days and held.until_on is not None and held.until_on < today:
        raise ConflictError(
            "Its end has passed: repeat the journal again.", code="blocked"
        )
    if not days:
        repeat(ctx, str(held.journal_id), {"every": held.every, "until": held.until_on})
        return
    journal = ctx.db.get(JournalEntry, held.journal_id)
    _takes_entries(ctx.db, journal)
    # the job makes them, each a draft a person still sends in
    held.next_on, held.stopped, held.set_by = days[0], False, ctx.actor_id
    ctx.db.flush()


def stop(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(JournalRepeat, UUID(str(record_id)))
    if held is None or held.tenant_id != ctx.tenant_id:
        raise NotFoundError("There is no such repeating entry.")
    held.stopped = True
    ctx.db.flush()


def why_waits(db: Session, held: Any, day: date) -> str:
    """Why no draft of ``day`` can be made yet, or "" where one can."""
    source = db.get(JournalEntry, held.journal_id)
    try:
        _takes_entries(db, source)
    except ConflictError as refused:
        return str(refused)
    if why := before_the_books(db, held.tenant_id, day):
        return f"{why} Stop this and start it again, leaving this day out."
    try:
        period = service._period_for_date(db, held.tenant_id, day)
    except AccountingError:
        return f"No month is made for {day.isoformat()}."
    if period.status == PeriodStatus.SOFT_CLOSED:
        return f"{period.name} is closed: whoever closes the months opens it."
    if period.status == PeriodStatus.LOCKED:
        return (
            f"{period.name} is locked and is not opened again: stop this and "
            "start it again, leaving this day out."
        )
    functional = _functional_currency(db, held.tenant_id)
    if functional and source.currency_code != functional:
        try:
            found = day_rate(
                db, held.tenant_id, source.currency_code, day, to=functional
            )
        except ConflictError:
            return f"There is no rate for {day.isoformat()}."
        least = db.scalar(
            select(func.min(JournalLine.debit + JournalLine.credit)).where(
                JournalLine.tenant_id == held.tenant_id,
                JournalLine.journal_id == held.journal_id,
            )
        )
        if least is not None and found is not None:
            if not Money.of(least * found.rate, currency(functional)).amount:
                return f"At the rate of {day.isoformat()} a line is nought."
    return ""


def waiting_in(
    db: Session, tenant_id: UUID, first: date, last: date
) -> list[tuple[str, str]]:
    """(what is missing, repeat id) for each running repeating entry's day of
    the month that has come and is not made."""
    found: list[tuple[str, str]] = []
    until = min(last, company_day(db, tenant_id, datetime.now(UTC)))
    for held in db.scalars(
        select(JournalRepeat).where(
            JournalRepeat.tenant_id == tenant_id,
            JournalRepeat.stopped.is_(False),
            JournalRepeat.next_on <= until,
        )
    ):
        journal = db.get(JournalEntry, held.journal_id)
        for day in _due(held, until):
            if day >= first and not _made(db, journal, day):
                why = why_waits(db, held, day)
                said = f"{held.title} of {day.isoformat()} is not made"
                found.append((f"{said}. {why}".strip(), str(held.id)))
    return found


def _draft(db: Session, held: Any, day: date, now: datetime) -> None:
    """One draft for ``day``, which ``why_waits`` has passed."""
    source = db.get(JournalEntry, held.journal_id)
    assert source is not None
    lines = list(
        db.scalars(
            select(JournalLine)
            .where(
                JournalLine.tenant_id == held.tenant_id,
                JournalLine.journal_id == source.id,
            )
            .order_by(JournalLine.line_number)
        )
    )
    period = service._period_for_date(db, held.tenant_id, day)
    head = {name: getattr(source, name) for name in (*_HEAD, *_TOTALS)}
    functional = _functional_currency(db, held.tenant_id)
    said = [{name: getattr(line, name) for name in _LINE} for line in lines]
    if functional and source.currency_code != functional:
        # a new document: the rate of its own day
        found = day_rate(db, held.tenant_id, source.currency_code, day, to=functional)
        if found is not None:
            head["exchange_rate"] = found.rate
            for row, (debit, credit) in zip(
                said,
                service._functional(tuple(lines), found.rate, functional),
                strict=True,
            ):
                row["debit_functional"], row["credit_functional"] = debit, credit
            for name in ("debit_functional", "credit_functional"):
                head[f"total_{name}"] = sum((row[name] for row in said), Decimal(0))
    journal_id = uuid4()
    mark = hashlib.sha256(f"repeat:{held.id}:{day}".encode()).hexdigest()
    number = _number(source, day)
    db.add(
        JournalEntry(
            id=journal_id,
            tenant_id=held.tenant_id,
            fiscal_period_id=period.id,
            number=number,
            kind=JournalKind.STANDARD,
            status=JournalStatus.DRAFT,
            entry_date=day,
            posting_date=day,
            source_owner="accounting",
            source_document_kind="journal",
            source_document_id=str(journal_id),
            source_version="1",
            source_fingerprint=mark,
            request_fingerprint=mark,
            made_by=held.set_by,
            created_at=now,
            updated_at=now,
            **head,
        )
    )
    db.flush()
    for line, row in zip(lines, said, strict=True):
        line_id = uuid4()
        db.add(
            JournalLine(
                id=line_id,
                tenant_id=held.tenant_id,
                journal_id=journal_id,
                created_at=now,
                updated_at=now,
                **row,
            )
        )
        db.flush()
        for said in db.scalars(
            select(JournalLineDimension).where(
                JournalLineDimension.tenant_id == held.tenant_id,
                JournalLineDimension.journal_line_id == line.id,
            )
        ):
            db.add(
                JournalLineDimension(
                    tenant_id=held.tenant_id,
                    journal_line_id=line_id,
                    dimension_id=said.dimension_id,
                    dimension_value_id=said.dimension_value_id,
                )
            )
    db.flush()


def _due(held: Any, today: date) -> Iterator[date]:
    """The days from the next one up to today, and within its end."""
    day = held.next_on
    number = 1
    while occurrence(held.first_on, held.every, number) <= day:
        number += 1
    while day <= today and (held.until_on is None or day <= held.until_on):
        yield day
        day = occurrence(held.first_on, held.every, number)
        number += 1


def make_due(db: Session, tenant_id: UUID, *, now: datetime) -> int:
    """A draft for each time that has come. One that cannot be made waits, is
    said to whoever closes the months, and holds no later one back: each is an
    entry of fixed amounts that stands by itself."""
    made = 0
    today = company_day(db, tenant_id, now)
    held_rows = db.scalars(
        select(JournalRepeat)
        .where(
            JournalRepeat.tenant_id == tenant_id,
            JournalRepeat.stopped.is_(False),
            JournalRepeat.next_on <= today,
        )
        .with_for_update(skip_locked=True)
    ).all()
    for held in held_rows:
        journal = db.get(JournalEntry, held.journal_id)
        waits: date | None = None
        last: date | None = None
        for day in _due(held, today):
            last = day
            # a day made before is not made again
            if _made(db, journal, day):
                continue
            why = why_waits(db, held, day)
            if why:
                waits = waits or day
                notices.tell_waiting(db, held, day, why, now)
                continue
            _draft(db, held, day, now)
            made += 1
            held.made += 1
        if waits is not None:
            # looked at again every time, until it is made or stopped
            held.next_on = waits
            continue
        if last is not None:
            number = 1
            while occurrence(held.first_on, held.every, number) <= last:
                number += 1
            held.next_on = occurrence(held.first_on, held.every, number)
        if held.until_on is not None and held.until_on < held.next_on <= today:
            held.stopped = True
    db.flush()
    return made


def repeat_journals_job(session: Session, scope: Any, run_context: Any) -> Any:
    from datetime import UTC

    made = make_due(session, scope.tenant_id, now=datetime.now(UTC))
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"made {made}", counters={"made": made})


__all__ = [
    "make_due",
    "missed",
    "missed_section",
    "occurrence",
    "repeat",
    "repeat_journals_job",
    "resume",
    "stop",
    "waiting_in",
    "why_waits",
]
