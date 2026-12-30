"""Figures from the ledger's own posted lines, and nothing else.

No balance is stored and no document is read, so a figure can't disagree with
the ledger. What was made or received and is not in the books is listed beside
it (:func:`unbooked`), never added in; a disagreement is returned
(:func:`ledger_differences`, ``BalanceSheet.difference``), never adjusted away.
Every amount is in the company currency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import AccountClass, JournalKind, JournalStatus
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    AccountingDimension,
    AccountingDimensionValue,
    JournalEntry,
    JournalLine,
    PostedLedgerDimension,
    PostedLedgerLine,
    PostingIntakeRow,
    RefusedBooking,
)
from dotmac_accounting.service import UNBOOKED, open_intake_rows, open_refusals

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class AccountTotal:
    account_id: UUID
    code: str
    name: str
    account_class: AccountClass
    is_cash: bool
    debit: Decimal
    credit: Decimal

    @property
    def net(self) -> Decimal:
        """Debit less credit."""
        return self.debit - self.credit


@dataclass(frozen=True, slots=True)
class IncomeStatement:
    revenue: Decimal
    expense: Decimal
    other_comprehensive_income: Decimal

    @property
    def result(self) -> Decimal:
        return self.revenue - self.expense


@dataclass(frozen=True, slots=True)
class BalanceSheet:
    assets: Decimal
    liabilities: Decimal
    equity: Decimal
    #: Revenue less expense not yet moved into equity by a closing entry.
    result_not_closed: Decimal
    other_comprehensive_income: Decimal

    @property
    def difference(self) -> Decimal:
        """Nought when the books agree."""
        return self.assets - (
            self.liabilities
            + self.equity
            + self.result_not_closed
            + self.other_comprehensive_income
        )


@dataclass(frozen=True, slots=True)
class CashAccount:
    account_id: UUID
    code: str
    name: str
    opening: Decimal
    received: Decimal
    paid: Decimal

    @property
    def closing(self) -> Decimal:
        return self.opening + self.received - self.paid


@dataclass(frozen=True, slots=True)
class Unbooked:
    #: What it is: a journal's number, or the source a consequence names.
    what: str
    on: date
    #: The journal's status, or the intake's state.
    state: str
    why: str
    #: In the company currency; None where the intake holds no journal.
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class Difference:
    journal_number: str
    problem: str


def _closing_journals(tenant_id: UUID):  # type: ignore[no-untyped-def]
    """Closing entries and what takes them back."""
    closing = select(JournalEntry.id).where(
        JournalEntry.tenant_id == tenant_id, JournalEntry.kind == JournalKind.CLOSING
    )
    return select(JournalEntry.id).where(
        JournalEntry.tenant_id == tenant_id,
        or_(
            JournalEntry.kind == JournalKind.CLOSING,
            JournalEntry.reverses_journal_id.in_(closing),
        ),
    )


@dataclass(frozen=True)
class DimensionTotal:
    dimension: str
    value: str
    code: str
    account: str
    debit: Decimal
    credit: Decimal


def dimension_totals(
    db: Session, scope: TenantScope, *, until: date, since: date | None = None
) -> tuple[DimensionTotal, ...]:
    """Posted lines by dimension value and account, closing entries left out."""
    wanted = [
        PostedLedgerLine.tenant_id == scope.tenant_id,
        PostedLedgerLine.posting_date <= until,
        PostedLedgerLine.journal_id.not_in(_closing_journals(scope.tenant_id)),
    ]
    if since is not None:
        wanted.append(PostedLedgerLine.posting_date >= since)
    rows = db.execute(
        select(
            AccountingDimension.name,
            AccountingDimensionValue.name,
            Account.code,
            Account.name,
            func.sum(PostedLedgerLine.debit),
            func.sum(PostedLedgerLine.credit),
        )
        .join(
            PostedLedgerDimension,
            PostedLedgerDimension.ledger_line_id == PostedLedgerLine.id,
        )
        .join(
            AccountingDimension,
            AccountingDimension.id == PostedLedgerDimension.dimension_id,
        )
        .join(
            AccountingDimensionValue,
            AccountingDimensionValue.id == PostedLedgerDimension.dimension_value_id,
        )
        .join(Account, Account.id == PostedLedgerLine.account_id)
        .where(*wanted)
        .group_by(
            AccountingDimension.name,
            AccountingDimensionValue.name,
            Account.code,
            Account.name,
        )
        .order_by(AccountingDimension.name, AccountingDimensionValue.name, Account.code)
    )
    return tuple(
        DimensionTotal(*row[:4], Decimal(row[4]), Decimal(row[5])) for row in rows
    )


def account_totals(
    db: Session,
    scope: TenantScope,
    *,
    until: date,
    since: date | None = None,
    closing_entries: bool = True,
    value_ids: list[UUID] | None = None,
) -> tuple[AccountTotal, ...]:
    """Each account with posted lines in the dates, by code: the trial balance.
    ``value_ids``: only lines that carry one of these dimension values."""
    wanted = [
        PostedLedgerLine.tenant_id == scope.tenant_id,
        PostedLedgerLine.posting_date <= until,
    ]
    if since is not None:
        wanted.append(PostedLedgerLine.posting_date >= since)
    if not closing_entries:
        wanted.append(
            PostedLedgerLine.journal_id.not_in(_closing_journals(scope.tenant_id))
        )
    if value_ids is not None:
        wanted.append(
            PostedLedgerLine.id.in_(
                select(PostedLedgerDimension.ledger_line_id).where(
                    PostedLedgerDimension.tenant_id == scope.tenant_id,
                    PostedLedgerDimension.dimension_value_id.in_(value_ids),
                )
            )
        )
    rows = db.execute(
        select(
            Account.id,
            Account.code,
            Account.name,
            AccountCategory.account_class,
            Account.is_cash,
            func.sum(PostedLedgerLine.debit),
            func.sum(PostedLedgerLine.credit),
        )
        .join(
            Account,
            (Account.tenant_id == PostedLedgerLine.tenant_id)
            & (Account.id == PostedLedgerLine.account_id),
        )
        .join(
            AccountCategory,
            (AccountCategory.tenant_id == Account.tenant_id)
            & (AccountCategory.id == Account.category_id),
        )
        .where(*wanted)
        .group_by(
            Account.id,
            Account.code,
            Account.name,
            AccountCategory.account_class,
            Account.is_cash,
        )
        .order_by(Account.code)
    )
    return tuple(
        AccountTotal(*row[:5], Decimal(row[5]), Decimal(row[6])) for row in rows
    )


def _sum(totals: tuple[AccountTotal, ...], account_class: AccountClass) -> Decimal:
    return sum((t.net for t in totals if t.account_class == account_class), ZERO)


def income_statement(
    db: Session, scope: TenantScope, *, since: date, until: date
) -> IncomeStatement:
    """Closing entries are left out, so closing a year does not empty it."""
    totals = account_totals(db, scope, since=since, until=until, closing_entries=False)
    return IncomeStatement(
        revenue=-_sum(totals, AccountClass.REVENUE),
        expense=_sum(totals, AccountClass.EXPENSE),
        other_comprehensive_income=-_sum(
            totals, AccountClass.OTHER_COMPREHENSIVE_INCOME
        ),
    )


def balance_sheet(db: Session, scope: TenantScope, *, as_of: date) -> BalanceSheet:
    """Every posted line up to ``as_of``, closing entries included: what a year
    has not yet moved into equity stands on its own line."""
    totals = account_totals(db, scope, until=as_of)
    return BalanceSheet(
        assets=_sum(totals, AccountClass.ASSET),
        liabilities=-_sum(totals, AccountClass.LIABILITY),
        equity=-_sum(totals, AccountClass.EQUITY),
        result_not_closed=-(
            _sum(totals, AccountClass.REVENUE) + _sum(totals, AccountClass.EXPENSE)
        ),
        other_comprehensive_income=-_sum(
            totals, AccountClass.OTHER_COMPREHENSIVE_INCOME
        ),
    )


def cash_report(
    db: Session, scope: TenantScope, *, since: date, until: date
) -> tuple[CashAccount, ...]:
    """The accounts marked "counts as cash" (``Account.is_cash``): the one
    definition of cash. An account no longer active keeps its figures."""
    before = {
        t.account_id: t.net
        for t in account_totals(db, scope, until=since - timedelta(days=1))
    }
    during = {
        t.account_id: t for t in account_totals(db, scope, since=since, until=until)
    }
    out = []
    for account in db.scalars(
        select(Account)
        .where(Account.tenant_id == scope.tenant_id, Account.is_cash.is_(True))
        .order_by(Account.code)
    ):
        moved = during.get(account.id)
        out.append(
            CashAccount(
                account.id,
                account.code,
                account.name,
                opening=before.get(account.id, ZERO),
                received=ZERO if moved is None else moved.debit,
                paid=ZERO if moved is None else moved.credit,
            )
        )
    return tuple(out)


def unbooked(db: Session, scope: TenantScope, *, until: date) -> tuple[Unbooked, ...]:
    """Made or received, and not in the books: journals not posted, and
    consequences the intake has not posted, refused ones included."""
    out = [
        Unbooked(
            journal.number,
            journal.posting_date,
            journal.status.value,
            journal.description,
            journal.total_debit_functional,
        )
        for journal in db.scalars(
            select(JournalEntry).where(
                JournalEntry.tenant_id == scope.tenant_id,
                JournalEntry.status.in_(UNBOOKED),
                JournalEntry.posting_date <= until,
            )
        )
    ]
    out += [
        Unbooked(
            f"{row.owner} {row.document_kind} {row.document_id}",
            row.business_date,
            row.state,
            row.waiting_reason or row.refusal_reason or "",
            None,
        )
        for row in db.scalars(
            open_intake_rows(scope.tenant_id).where(
                PostingIntakeRow.business_date <= until
            )
        )
    ]
    out += [
        Unbooked(
            f"{row.owner} {row.document_kind} {row.document_id}",
            row.day,
            "refused",
            row.reason,
            None,
        )
        for row in db.scalars(
            open_refusals(scope.tenant_id).where(RefusedBooking.day <= until)
        )
    ]
    return tuple(sorted(out, key=lambda item: (item.on, item.what)))


def ledger_differences(db: Session, scope: TenantScope) -> tuple[Difference, ...]:
    """Journals whose lines and posted lines disagree. Nothing is changed."""
    tenant_id = scope.tenant_id
    booked = (JournalStatus.POSTED, JournalStatus.REVERSED)
    journal_side = {
        row.id: row
        for row in db.execute(
            select(
                JournalLine.id,
                JournalLine.account_id,
                JournalLine.debit_functional.label("debit"),
                JournalLine.credit_functional.label("credit"),
                JournalEntry.number,
            )
            .join(
                JournalEntry,
                (JournalEntry.tenant_id == JournalLine.tenant_id)
                & (JournalEntry.id == JournalLine.journal_id),
            )
            .where(JournalLine.tenant_id == tenant_id, JournalEntry.status.in_(booked))
        )
    }
    found: set[Difference] = set()
    for line in db.scalars(
        select(PostedLedgerLine).where(PostedLedgerLine.tenant_id == tenant_id)
    ):
        source = journal_side.pop(line.journal_line_id, None)
        if source is None:
            found.add(Difference(line.journal_number, "posted line without journal"))
        elif (source.account_id, source.debit, source.credit) != (
            line.account_id,
            line.debit,
            line.credit,
        ):
            found.add(Difference(line.journal_number, "posted line differs"))
    found.update(
        Difference(row.number, "line not posted") for row in journal_side.values()
    )
    return tuple(sorted(found, key=lambda d: (d.journal_number, d.problem)))


__all__ = [
    "AccountTotal",
    "BalanceSheet",
    "CashAccount",
    "Difference",
    "IncomeStatement",
    "Unbooked",
    "account_totals",
    "balance_sheet",
    "cash_report",
    "income_statement",
    "ledger_differences",
    "unbooked",
]
