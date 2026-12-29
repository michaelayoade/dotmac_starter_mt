"""A journal made by hand on its page: the head, then each line.

A draft may still be out of balance while it is typed; it is sent in, approved
and posted only when its debits and credits agree.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.doctype_resource import FileRefusal, FileTaken
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import MoneyError, exact_amount
from dotmac_kernel.money import currency as unit_of
from dotmac_kernel.rates import document_rate
from dotmac_kernel.record_numbers import give_one
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.taken_back import ended_by_step
from sqlalchemy import select

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountingError,
    AccountKind,
    JournalKind,
    JournalStatus,
    PeriodStatus,
)
from dotmac_accounting.ledger import (
    _functional_currency,
    before_the_books,
    given_rate,
)
from dotmac_accounting.ledger_settings import JOURNAL_FILE_MONTH_OPEN
from dotmac_accounting.models import (
    JOURNAL_NUMBER,
    Account,
    JournalEntry,
    JournalLine,
)
from dotmac_accounting.module_accounts import hand_refusal
from dotmac_accounting.posting_settings import VOID_SECOND_PERSON
from dotmac_accounting.same_entry import (
    ANOTHER_ENTRY,
    ENDED,
    SaidLine,
    entry_here,
    held_as,
)

#: What a person can do who still types it, on the page or in a file.
_LATER_DAY = "Give a later day; if the balances lack it, correct them."


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def create_hand_journal(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    day = values["posting_date"]
    if why := before_the_books(ctx.db, ctx.tenant_id, day):
        raise _refuse(f"{why} {_LATER_DAY}")
    functional = _functional_currency(ctx.db, ctx.tenant_id)
    currency = values.get("currency_code") or functional
    given = given_rate(values)
    rate = Decimal(1)
    if functional:
        rate = document_rate(
            ctx.db,
            ctx.tenant_id,
            currency,
            day,
            actor_id=ctx.actor_id,
            document=("journal", record_id),
            given=given,
            reason=str(values.get("rate_reason") or ""),
            to=functional,
        ) or Decimal(1)
    if not functional or rate <= 0 or (currency == functional) != (rate == 1):
        raise _refuse("Give a rate for a foreign currency, and only for one.")
    said = str(values.get("description") or "").strip()
    if not said:
        raise _refuse("Say what it is.")
    try:
        period = service._period_for_date(ctx.db, ctx.tenant_id, day)
    except AccountingError as exc:
        raise _refuse(str(exc)) from exc
    old = str(values.get("old_number") or "").strip() or None
    if old and _standing(ctx, old):
        raise _refuse("A journal that still stands has this old number.")
    fingerprint = hashlib.sha256(str(record_id).encode()).hexdigest()
    nought = Decimal(0)
    number = give_one(
        ctx.db,
        ctx.tenant_id,
        JournalEntry.__table__.c.number,
        JOURNAL_NUMBER,
        record_id,
    )
    ctx.db.add(
        JournalEntry(
            id=record_id,
            tenant_id=ctx.tenant_id,
            fiscal_period_id=period.id,
            number=number,
            old_number=old,
            kind=JournalKind.STANDARD,
            status=JournalStatus.DRAFT,
            entry_date=day,
            posting_date=day,
            description=said,
            reference=(str(values.get("reference") or "").strip() or None),
            currency_code=currency,
            exchange_rate=rate,
            total_debit=nought,
            total_credit=nought,
            total_debit_functional=nought,
            total_credit_functional=nought,
            source_owner="accounting",
            source_document_kind="journal",
            source_document_id=str(record_id),
            source_version="1",
            source_fingerprint=fingerprint,
            request_fingerprint=fingerprint,
            made_by=person_asking(ctx.db),
            created_at=ctx.now,
            updated_at=ctx.now,
        )
    )
    ctx.db.flush()
    return record_id


def exact_sides(line: Mapping[str, Any], code: str) -> tuple[Decimal, Decimal]:
    """A line's debit and credit as they are given: one with more decimals than its
    currency has is refused and never rounded (D-2493)."""
    try:
        unit = unit_of(code)
    except MoneyError:
        raise BadRequestError(f"{code} is no currency") from None
    return (
        exact_amount(line.get("debit") or 0, unit),
        exact_amount(line.get("credit") or 0, unit),
    )


def _standing(ctx: ListContext, old: str) -> bool:
    """A journal that isn't void or reversed already came under this number."""
    found = ctx.db.scalar(
        select(JournalEntry.id)
        .where(
            JournalEntry.tenant_id == ctx.tenant_id,
            JournalEntry.old_number == old,
            JournalEntry.status.not_in(ENDED),
        )
        .limit(1)
    )
    return found is not None


def draft_by_hand(journal: JournalEntry) -> bool:
    """Still as a file or a person left it: never sent in, approved or posted."""
    return (
        journal.status == JournalStatus.DRAFT
        and journal.source_owner == "accounting"
        and journal.posted_at is None
        and journal.approved_at is None
    )


def void_stands(ctx: ListContext, record_id: UUID) -> str:
    """Voiding by hand names one person. Where somebody else must approve it,
    it is not done on one person's press: taking a load back leaves it, and
    says where it is asked."""
    if resolve(ctx.db, VOID_SECOND_PERSON, tenant_id=ctx.tenant_id):
        return (
            "Somebody else must approve voiding a journal: ask to void it on the "
            "list of journals."
        )
    return ""


JOURNAL_TAKEN_BACK = ended_by_step(
    "void",
    "Voided",
    "Correct or void a journal on its own page.",
    done=lambda journal: journal.status == JournalStatus.VOID,
    draft=draft_by_hand,
    stands=void_stands,
)


def whole_journal(
    ctx: ListContext,
    journal: Mapping[str, Any],
    lines: Sequence[tuple[str, Mapping[str, Any]]],
) -> FileRefusal | FileTaken | None:
    """A journal from a file is taken whole: what a draft typed by hand may still
    lack is asked here, before any of it is saved, and at last whether it stands
    here already. That the account is in use and takes the currency is each line's
    own refusal."""
    if len(lines) < 2:
        return FileRefusal("two_lines", "A journal has two lines or more")
    functional = _functional_currency(ctx.db, ctx.tenant_id)
    currency = str(journal.get("currency_code") or functional).upper()
    debits = credits = Decimal(0)
    sides: list[tuple[Decimal, Decimal]] = []
    for at, (_, line) in enumerate(lines):
        try:
            debit, credit = exact_sides(line, currency)
        except BadRequestError as no:
            return FileRefusal("not_exact", str(no), "debit", at)
        if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
            return FileRefusal(
                "one_side", "A line has one side, above nought", "debit", at
            )
        debits, credits = debits + debit, credits + credit
        sides.append((debit, credit))
    # the company-currency figures follow from the one rate: they agree with these
    if debits != credits:
        return FileRefusal("not_balanced", "Debits and credits don't agree")
    if functional and currency != functional and not journal.get("given_rate"):
        return FileRefusal(
            "rate_needed", "Give the rate of a foreign currency", "given_rate"
        )
    try:
        day = date.fromisoformat(str(journal.get("posting_date") or ""))
    except ValueError:
        return None  # the record's own create says why
    if why := before_the_books(ctx.db, ctx.tenant_id, day):
        return FileRefusal("before_books", f"{why} {_LATER_DAY}", "posting_date")
    if resolve(ctx.db, JOURNAL_FILE_MONTH_OPEN, tenant_id=ctx.tenant_id):
        try:
            month = service._period_for_date(ctx.db, ctx.tenant_id, day)
        except AccountingError:
            return None  # as above
        if month.status not in (PeriodStatus.OPEN, PeriodStatus.REOPENED):
            return FileRefusal(
                "month_closed",
                "The month of the posting date isn't open",
                "posting_date",
            )
    if why := str(journal.get(ANOTHER_ENTRY) or "").strip():
        return FileTaken(
            {name: said for name, said in journal.items() if name != ANOTHER_ENTRY},
            [line for _, line in lines],
            {ANOTHER_ENTRY: why},
        )
    if any(not line.get("account_id") for _, line in lines):
        return None  # each line's own create says so
    said: list[SaidLine] = [
        (UUID(str(line["account_id"])), debit, credit)
        for (_, line), (debit, credit) in zip(lines, sides, strict=True)
    ]
    here = entry_here(ctx.db, ctx.tenant_id, day=day, currency=currency, lines=said)
    return None if here is None else held_as(here)


def create_hand_line(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    journal = ctx.db.get(JournalEntry, values["journal_id"], with_for_update=True)
    if journal is None or journal.tenant_id != ctx.tenant_id:
        raise _refuse("Choose a journal.")
    if journal.status != JournalStatus.DRAFT or journal.source_owner != "accounting":
        raise _refuse("Only a draft made by hand takes lines.")
    # whoever voids it must have seen every line
    if journal.void_asked_by is not None:
        raise _refuse("voiding this journal was asked: keep it or void it first")
    account = ctx.db.get(Account, values["account_id"])
    if account is None or account.tenant_id != ctx.tenant_id:
        raise _refuse("Choose an account.")
    if not (
        account.is_active
        and account.posting_allowed
        and account.kind == AccountKind.POSTING
    ):
        raise _refuse(f"Account {account.code} is not open for booking.")
    if account.currency_code not in (None, journal.currency_code):
        raise _refuse(f"Account {account.code} takes {account.currency_code} only.")
    try:
        debit, credit = exact_sides(values, journal.currency_code)
    except BadRequestError as no:
        raise _refuse(str(no)) from None
    if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
        raise _refuse("A line has one side, above nought.")
    if why := hand_refusal(ctx.db, ctx.tenant_id, [account.id], journal.reference):
        raise _refuse(why)
    lines = list(
        ctx.db.scalars(
            select(JournalLine)
            .where(
                JournalLine.tenant_id == ctx.tenant_id,
                JournalLine.journal_id == journal.id,
            )
            .order_by(JournalLine.line_number)
        )
    )
    line = JournalLine(
        id=record_id,
        tenant_id=ctx.tenant_id,
        journal_id=journal.id,
        line_number=max((row.line_number for row in lines), default=0) + 1,
        account_id=account.id,
        description=values.get("description"),
        debit=debit,
        credit=credit,
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    lines.append(line)
    # rounding is spread over the whole entry, so every line is said again
    home = _functional_currency(ctx.db, ctx.tenant_id)
    for row, (home_debit, home_credit) in zip(
        lines,
        service._functional(tuple(lines), journal.exchange_rate, home),
        strict=True,
    ):
        if not home_debit + home_credit:
            raise _refuse(f"At this rate a line is nought in {home}.")
        row.debit_functional, row.credit_functional = home_debit, home_credit
    ctx.db.add(line)
    journal.total_debit = sum((row.debit for row in lines), Decimal(0))
    journal.total_credit = sum((row.credit for row in lines), Decimal(0))
    journal.total_debit_functional = sum(
        (row.debit_functional for row in lines), Decimal(0)
    )
    journal.total_credit_functional = sum(
        (row.credit_functional for row in lines), Decimal(0)
    )
    ctx.db.flush()
    return record_id


__all__ = [
    "JOURNAL_TAKEN_BACK",
    "create_hand_journal",
    "create_hand_line",
    "draft_by_hand",
    "exact_sides",
    "void_stands",
    "whole_journal",
]
