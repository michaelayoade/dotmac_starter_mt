"""What still stands before a month closes.

Each module names its own open things for a period by contributing to
``accounting.month_open_items``, without importing this module:

    Partner(code, target)  where target has
      label: str                what these are, in words
      right: str                who may see them one by one
      level: SettingSpec[str]   "nothing", "warn" or "block"; warn at the start
      open_in(db, tenant_id, first_day, last_day)
                                -> [(words, record kind or "", record id or "")]

The month page lists them, "Close" refuses while a kind set to block has any,
and closing keeps what was left open beside the month, which is what the preview
of "Close" shows. A module that is switched off is still asked; one the
application never loaded says nothing. One that is asked
and does not answer stops the close and the lock, by its name. An error is never
"nothing open". What stops a close
today keeps stopping it; entries not booked are only listed here as well.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time
from functools import cache, partial
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import standing as kernel
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    held_by,
)
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Tenant
from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    NotHere,
    money_checks,
    money_totals,
)
from dotmac_kernel.records import Entry
from dotmac_kernel.standing import (
    Standing,
    source_of,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_accounting import month_memory
from dotmac_accounting.models import (
    AccountClass,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    MoneyException,
    MonthLeftOpen,
    PostedLedgerLine,
    RefusedBooking,
    Revaluation,
)
from dotmac_accounting.posting_settings import (
    MONTH_FINDINGS,
    MONTH_FOREIGN_BALANCES,
    MONTH_REVALUATION,
    MONTH_TOTALS_CONTROL,
    MONTH_VAT_CONTROL,
    MONTH_YEAR_OPEN,
)

OPEN_POINT: Final = "accounting.month_open_items"
#: A control set so does not stop the month; whoever closes it says why.
REASON: Final = "reason"
_LOG: Final = logging.getLogger(__name__)


class _Unbooked:
    code = "accounting_unbooked"
    label = "Entries not booked"
    right = "accounting.journal.read"
    level = None  # stopping the close is the older setting's to say

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        journals = db.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.status.in_(("DRAFT", "SUBMITTED", "APPROVED")),
                JournalEntry.posting_date.between(first, last),
            )
            .order_by(JournalEntry.posting_date)
        ).all()
        refused = db.scalars(
            select(RefusedBooking).where(
                RefusedBooking.tenant_id == tenant_id,
                RefusedBooking.settled_at.is_(None),
                RefusedBooking.day.between(first, last),
            )
        ).all()
        # repeats imports the manifest, which imports this module
        from dotmac_accounting.repeats import waiting_in

        return (
            [
                (f"Journal {x.number} is not posted", "accounting.journal", str(x.id))
                for x in journals
            ]
            + [(f"A {x.owner} booking was refused", "", "") for x in refused]
            + [
                (said, "accounting.journal_repeat", record)
                for said, record in waiting_in(db, tenant_id, first, last)
            ]
        )


class _Findings:
    code = "accounting_findings"
    label = "Findings of the money checks"
    right = "accounting.exception.read"
    level = MONTH_FINDINGS

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        rows = db.scalars(
            select(MoneyException)
            .where(
                MoneyException.tenant_id == tenant_id,
                or_(MoneyException.since.is_(None), MoneyException.since <= last),
            )
            .order_by(MoneyException.since)
        ).all()
        return [(x.what, "", "") for x in rows]


class _Revaluation:
    code = "accounting_revaluation"
    label = "Revaluation of foreign balances"
    right = "accounting.fiscal_year.read"
    level = MONTH_REVALUATION

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        # closing imports the manifest, which imports this module
        from dotmac_accounting.closing import _revalued_accounts
        from dotmac_accounting.ledger import _functional_currency

        functional = _functional_currency(db, tenant_id)
        # a balance, not a line: what is paid off has nothing to revalue
        foreign = functional and db.scalar(
            select(PostedLedgerLine.account_id)
            .where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.account_id.in_(_revalued_accounts(db, tenant_id)),
                PostedLedgerLine.posting_date <= last,
                PostedLedgerLine.currency_code != functional,
            )
            .group_by(PostedLedgerLine.account_id, PostedLedgerLine.currency_code)
            .having(
                func.sum(PostedLedgerLine.original_debit)
                != func.sum(PostedLedgerLine.original_credit)
            )
            .limit(1)
        )
        done = db.scalar(
            select(Revaluation.id)
            .where(
                Revaluation.tenant_id == tenant_id,
                Revaluation.status == "booked",
                Revaluation.as_of == last,
            )
            .limit(1)
        )
        if not foreign:
            return []
        if not done:
            return [(f"Not revalued at {last.isoformat()}", "", "")]
        booked_at = db.scalar(
            select(func.max(PostedLedgerLine.posted_at)).where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.source_document_kind == "revaluation_end",
                PostedLedgerLine.source_document_id == str(done),
            )
        )
        since = db.scalar(
            select(PostedLedgerLine.id)
            .where(
                PostedLedgerLine.tenant_id == tenant_id,
                PostedLedgerLine.account_id.in_(_revalued_accounts(db, tenant_id)),
                PostedLedgerLine.posting_date <= last,
                PostedLedgerLine.posted_at > booked_at,
                # an earlier month's pair comes to nothing by this day
                PostedLedgerLine.source_document_kind.not_in(
                    ("revaluation_end", "revaluation_back")
                ),
            )
            .limit(1)
        )
        if since is None:
            return []
        return [
            (
                f"Posted to since the revaluation at {last.isoformat()}: take it "
                "back and book it again (the next month must be open too)",
                "",
                "",
            )
        ]


class _ForeignBalances:
    """Named, not revalued: whether it is to be, a person says on the account."""

    code = "accounting_foreign_balances"
    label = "Balances in another currency, neither revalued nor marked never"
    right = "accounting.account.read"
    level = MONTH_FOREIGN_BALANCES

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        # closing imports the manifest, which imports this module
        from dotmac_accounting.closing import unmarked_foreign
        from dotmac_accounting.ledger import _functional_currency

        functional = _functional_currency(db, tenant_id)
        if not functional:
            return []
        return [
            (
                f"{code} {name} holds {', '.join(currencies)} and is not revalued: "
                "say on the account whether it is, or never",
                "accounting.account",
                str(account_id),
            )
            for account_id, code, name, currencies in unmarked_foreign(
                db, tenant_id, functional=functional, last=last
            )
        ]


def year_not_closed(db: Session, tenant_id: UUID, last: date) -> str | None:
    """The name of the fiscal year that ends on ``last`` while its revenue or
    expense has not been emptied by a closing entry."""
    # closing imports the manifest, which imports this module
    from dotmac_accounting import reports

    year = db.scalar(
        select(FiscalYear).where(
            FiscalYear.tenant_id == tenant_id, FiscalYear.end_date == last
        )
    )
    if year is None:
        return None
    totals = reports.account_totals(
        db, TenantScope(tenant_id), since=year.start_date, until=year.end_date
    )
    results = (AccountClass.REVENUE, AccountClass.EXPENSE)
    if any(x.net and x.account_class in results for x in totals):
        return year.name
    return None


class _YearOpen:
    code = "accounting_year_open"
    label = "The year is not closed"
    right = "accounting.fiscal_year.read"
    level = MONTH_YEAR_OPEN

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        name = year_not_closed(db, tenant_id, last)
        return [] if name is None else [(f"{name} is not closed", "", "")]


#: The ledger's own comparisons with what another application says it sent.
_FIGURE: Final = "ledger.figure_"
_FIGURE_TAX: Final = "ledger.figure_tax_differs"
#: A person's word on a total, with who, when and why: an answer, not a difference.
#: It stays a finding; what it makes the books differ by is compared as ever.
_FIGURE_WORD: Final = "ledger.figure_word_against_sender"


def _found(db: Session, tenant_id: UUID, check: MoneyCheck) -> tuple[MoneyRow, ...]:
    """The check as it stands now, not as the last run of the job found it."""
    try:
        return check.find(db, tenant_id)
    except NotHere:  # there is nothing it could look at
        return ()


def _of(check: MoneyCheck, row: MoneyRow) -> MoneyRow:
    """The row, its check part of what stays the same about it."""
    # money_checks imports the service, which imports this module
    from dotmac_accounting.money_checks import Keyed

    key = f"{check.code} {getattr(row, 'key', row.record)}"
    return Keyed(row.record, row.since, row.amount, key)


class _DailyTotals:
    """Any that stands stops every month: the comparisons are of balances since
    the first figure, so no difference belongs to one month alone."""

    code = "accounting_daily_totals"
    label = "Daily totals that differ or are missing"
    right = "accounting.journal.read"
    level = MONTH_TOTALS_CONTROL

    def rows(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[MoneyRow]:
        return [
            _of(check, row)
            for check in money_checks()
            if check.code.startswith(_FIGURE)
            and check.code not in (_FIGURE_TAX, _FIGURE_WORD)
            and not check.informs
            for row in _found(db, tenant_id, check)
        ]

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        found = [(row.record, "", "") for row in self.rows(db, tenant_id, first, last)]
        return [*found, *self.words(db, tenant_id, first, last)]

    def words(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """What stands open that is no money line."""
        found: list[tuple[str, str, str]] = []
        # total_vat imports the ledger, which imports this module's settings
        from dotmac_accounting.total_vat import STILL_BOOKING, _not_all_here, _unread

        if missing := _not_all_here(db, tenant_id, first, last):
            found.append((missing, "", ""))
        # asked here, for books without a tax register file nothing
        if unread := _unread(db, tenant_id, first, last):
            found.append((unread, "", ""))
        for asked in STILL_BOOKING:
            found += [(said, "", "") for said in asked(db, tenant_id, last)]
        return found


class _VatRegister:
    code = "accounting_vat_register"
    label = "VAT register that differs from the ledger"
    right = "accounting.report.read"
    level = MONTH_VAT_CONTROL

    def rows(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[MoneyRow]:
        taxed = tuple(f"{total.code} " for total in money_totals() if total.tax)
        found = [
            _of(check, row)
            for check in money_checks()
            if check.code == _FIGURE_TAX
            for row in _found(db, tenant_id, check)
        ]
        # money_checks imports the service, which imports this module
        from dotmac_accounting.money_checks import control_accounts_at

        # as both stood when the month ended: what is made good later is not
        # in this month
        try:
            held = control_accounts_at(db, tenant_id, last)
        except NotHere:
            held = ()
        from dotmac_accounting.total_vat import APART

        # daily totals of another application, day by day of this month
        days = [row for asked in APART for row in asked(db, tenant_id, first, last)]
        return [*found, *(x for x in held if x.record.startswith(taxed)), *days]

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        found = [(row.record, "", "") for row in self.rows(db, tenant_id, first, last)]
        return [*found, *self.words(db, tenant_id, first, last)]

    def words(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        """What stands open that is no money line."""
        from dotmac_accounting import total_vat

        found: list[tuple[str, str, str]] = []
        # without a register here nothing can differ from it
        try:
            register: Any = active_contributions(total_vat.VAT_REGISTER_POINT)
        except ContributionError:
            register = ()
        if register and (why := total_vat.FILING_CHECK.ask(db, tenant_id, first, last)):
            # totals not all here or not all read are the other control's to say
            theirs = why in (
                total_vat._not_all_here(db, tenant_id, first, last),
                total_vat._unread(db, tenant_id, first, last),
            )
            lost = total_vat._never_came(db, tenant_id, last)
            if not theirs and not any(why.startswith(line) for line in lost):
                found.append((why, "", ""))
        return found


_CONTROLS: Final = (_DailyTotals(), _VatRegister())
_OWN: Final = (
    *_CONTROLS,
    _Unbooked(),
    _Findings(),
    _Revaluation(),
    _ForeignBalances(),
    _YearOpen(),
)


def _sources() -> list[Any]:
    # not caught: if who has to answer can't be read, nothing closes
    found: Any = active_contributions(OPEN_POINT)
    return [*_OWN, *(source_of(OPEN_POINT, x) for x in found)]


def present_codes() -> set[str]:
    return {getattr(x, "code", type(x).__name__) for x in _sources()}


def remember(
    db: Session, tenant_id: UUID, now: datetime, *, only_new: bool = False
) -> None:
    month_memory.remember(db, tenant_id, _sources(), now, only_new=only_new)


def standing(db: Session, tenant_id: UUID, first: date, last: date) -> list[Standing]:
    """Every kind with something open, less those set to "nothing"."""
    out = []
    for source in _sources():
        code = getattr(source, "code", type(source).__name__)
        try:
            with db.begin_nested():  # a failed question leaves the save usable
                out += kernel.standing(db, tenant_id, [(code, source)], first, last)
        except Exception:
            _LOG.exception("month end: %s did not answer", code)
            label = str(getattr(source, "label", code))
            right = str(getattr(source, "right", "accounting.fiscal_year.read"))
            items = [(f"{label}: could not be checked", "", "")]
            out.append(Standing(code, label, right, kernel.BLOCK, items))
    # asked before by a module this program no longer has: never "in order"
    for row in month_memory.absent(db, tenant_id, present_codes()):
        if row.stopped_at is None:
            said = month_memory.not_checked(row)
            items = [(f"{said} (asked for by {row.set_by})", "", "")]
            out.append(
                Standing(
                    row.code, said, "accounting.fiscal_year.read", row.level, items
                )
            )
    return out


def _held() -> dict[str, str]:
    """Kinds whose module is switched off, with the words that say so: the
    pages to close them don't open."""
    try:
        entries: Any = active_contributions(OPEN_POINT)
    except ContributionError:  # nothing is composed
        return {}
    return {
        str(getattr(x.target, "code", type(x.target).__name__)): said
        for x in entries
        if (said := held_by(OPEN_POINT, x))
    }


def _controls(db: Session, period: Any) -> list[Standing]:
    codes = {source.code for source in _CONTROLS}
    found = standing(db, period.tenant_id, period.start_date, period.end_date)
    return [kind for kind in found if kind.code in codes]


def open_controls(db: Session, period: Any) -> list[str]:
    """What the required controls have open, line by line."""
    return [
        f"{kind.label}: {item[0]}"
        for kind in _controls(db, period)
        for item in kind.items
    ]


def open_marks(db: Session, period: Any) -> list[str]:
    """What the approval's digest holds of what stands open: per money line its
    check, ledger account, currency and difference, never its running words; the
    other lines as said. Never shown."""
    codes = {kind.code for kind in _controls(db, period)}
    found = []
    for control in _CONTROLS:
        if control.code not in codes:
            continue
        try:
            with db.begin_nested():
                rows = control.rows(
                    db, period.tenant_id, period.start_date, period.end_date
                )
                words = control.words(
                    db, period.tenant_id, period.start_date, period.end_date
                )
        except Exception:
            _LOG.exception("month end: %s did not answer", control.code)
            found.append(f"{control.code}: could not be read")
            continue
        found += [
            f"{control.code}|{getattr(row, 'key', row.record)}|"
            + ("" if row.amount is None else f"{row.amount.normalize():f}")
            for row in rows
        ]
        found += [f"{control.code}|{item[0]}" for item in words]
    return sorted(found)


def open_control_counts(db: Session, period: Any) -> list[str]:
    """Which required controls stand open and how many lines, for a reader whose
    rights are not known."""
    return [
        f"{kind.label}: {len(kind.items)} line(s)" for kind in _controls(db, period)
    ]


def open_with_reason(db: Session, period: Any) -> list[str]:
    """The required controls with something open that a reason passes."""
    return [kind.label for kind in _controls(db, period) if kind.level == REASON]


def why_not(db: Session, period: Any) -> str | None:
    """The kinds that are set to stop the close and have something open."""
    found = standing(db, period.tenant_id, period.start_date, period.end_date)
    said = kernel.why_not(found, "Still open")
    if said is None:
        return None
    held = _held()
    stopping = [x.code for x in found if x.level == kernel.BLOCK]
    return " ".join([said, *(held[code] for code in stopping if code in held)])


def left_open(db: Session, period: Any, now: datetime) -> list[MonthLeftOpen]:
    """What is open as the month closes, kept beside it. Each line carries the
    right of its kind and is shown only to who holds it, as on the open month.
    A kind that names people for some readers only (``kept_at_close = False``)
    is left out altogether: its figures stand in its own kind."""
    rows = []
    unkept = {
        getattr(x, "code", type(x).__name__)
        for x in _sources()
        if not getattr(x, "kept_at_close", True)
    }
    for found in standing(db, period.tenant_id, period.start_date, period.end_date):
        if found.code in unkept:
            continue
        words = [(item[0], 1) for item in found.items[: kernel.SHOWN]]
        if more := len(found.items) - len(words):
            words.append((f"and {more} more", more))
        rows += [
            MonthLeftOpen(
                id=uuid4(),
                tenant_id=period.tenant_id,
                period_id=period.id,
                what=found.label[:120],
                item=text[:400],
                closed_at=now,
                read_right=found.right,
                stands_for=number,
            )
            for text, number in words
        ]
    # stopped asking: the month still shows that nobody checked
    for row in month_memory.absent(db, period.tenant_id, present_codes()):
        if row.stopped_at is not None:
            rows.append(
                MonthLeftOpen(
                    id=uuid4(),
                    tenant_id=period.tenant_id,
                    period_id=period.id,
                    what=month_memory.not_checked(row)[:120],
                    item=f"no longer asked: {row.stop_reason}"[:400],
                    closed_at=now,
                    read_right="accounting.fiscal_year.read",
                )
            )
    return rows


def _may(ctx: Any, right: str) -> bool:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person: Any = signed_in_person(ctx.db)
    return (
        tenant is not None
        and person is not None
        and str(person.id) == ctx.actor_id
        and authorize_party(ctx.db, tenant=tenant, party=person, code=right)
    )


def _kept(ctx: Any, period: Any, may: Any) -> list[Entry]:
    """What was left open at a closing: each line this person holds the right of,
    and for the rest how many per kind and closing, as the open month counts what
    they may not see. There is no other page of these lines."""
    rows = ctx.db.scalars(
        select(MonthLeftOpen)
        .where(
            MonthLeftOpen.tenant_id == ctx.tenant_id,
            MonthLeftOpen.period_id == period.id,
        )
        .order_by(MonthLeftOpen.closed_at.desc(), MonthLeftOpen.what)
    )
    shown: list[Entry] = []
    counted: dict[tuple[datetime, str], int] = {}
    for row in rows:
        if row.read_right and may(row.read_right):
            said = f"Left open at closing, {row.what}: {row.item}"
            shown.append(Entry(f"kept:{row.id}", row.closed_at, "", said))
        else:
            key = (row.closed_at, row.what)
            counted[key] = counted.get(key, 0) + row.stands_for
    return [
        *shown,
        *(
            Entry(f"kept:n{n}", when, "", f"Left open at closing, {what}: {count}")
            for n, ((when, what), count) in enumerate(counted.items())
        ),
    ]


def section(ctx: Any, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    """The month's page: what stands now, and what was left open at a closing.
    Who may not see a kind's records sees how many there are."""
    period = ctx.db.get(FiscalPeriod, UUID(str(record_id)))
    if period is None or period.tenant_id != ctx.tenant_id:
        return []
    may = cache(partial(_may, ctx))  # asked once per right
    kept = _kept(ctx, period, may)
    if period.status not in ("OPEN", "REOPENED"):
        return kept[offset : offset + limit]
    when = datetime.combine(
        period.end_date, time(), tzinfo=company_zone(ctx.db, ctx.tenant_id)
    )
    found = standing(ctx.db, ctx.tenant_id, period.start_date, period.end_date)
    held = _held()
    switched_off = [
        Entry(f"held:{x.code}", when, "", held[x.code], badge="open")
        for x in found
        if x.code in held
    ]
    total = sum(len(x.items) for x in found)
    lines = kernel.entries(found, may, when, limit=total, offset=0)
    return [*switched_off, *lines, *kept][offset : offset + limit]


__all__ = ["OPEN_POINT", "left_open", "section", "standing", "why_not"]
