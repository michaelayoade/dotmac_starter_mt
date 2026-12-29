"""The ledger's reports on the shared report page.

Every row is worked out from :mod:`dotmac_accounting.reports` at the moment of
asking: nothing is stored. A period without a last day runs until today.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.display import company_currency
from dotmac_kernel.page_types import Report, nav_item, page_slot
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting import reports
from dotmac_accounting.budgets import budget_rows
from dotmac_accounting.contracts import AccountClass
from dotmac_accounting.management_reports import (
    changes_in_equity,
    management_accounts,
)
from dotmac_accounting.models import Account, PostedLedgerLine
from dotmac_accounting.posting_settings import FUNCTIONAL_CURRENCY
from dotmac_accounting.statements import cash_flow_rows, statement_rows

READ = "accounting.report.read"
EXPORT = "accounting.report.export"

Rows = Callable[[Session, TenantScope, DatasetQuery], Iterable[Mapping[str, object]]]


@dataclass(frozen=True, slots=True)
class _Worked:
    """A reader of rows that are worked out, in the order they are made."""

    rows: Rows

    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        currency = str(
            resolve(db, FUNCTIONAL_CURRENCY, scope=SettingScope.tenant(scope.tenant_id))
            or company_currency(db, scope.tenant_id)
        )
        return [
            {**row, "id": f"{number:07d}", "currency": currency}
            for number, row in enumerate(self.rows(db, scope, query))
        ]

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._all(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        rows = self._all(db, scope, query)
        if query.after is not None:
            rows = [row for row in rows if str(row["id"]) > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, str(shown[-1]["id"]) if more else None)


def _until(query: DatasetQuery) -> date:
    return query.period_end or query.moment.astimezone(query.zone).date()


def _trial(closing_entries: bool) -> Rows:
    def rows(
        db: Session, scope: TenantScope, query: DatasetQuery
    ) -> Iterable[Mapping[str, object]]:
        for total in reports.account_totals(
            db,
            scope,
            until=_until(query),
            since=query.period_start,
            closing_entries=closing_entries,
        ):
            yield {
                "code": total.code,
                "account": total.name,
                "debit": total.debit,
                "credit": total.credit,
                "net": total.net,
            }

    return rows


_trial_balance = _trial(True)


_RESULT_CLASSES = {
    AccountClass.REVENUE: "Revenue",
    AccountClass.EXPENSE: "Expense",
    AccountClass.OTHER_COMPREHENSIVE_INCOME: "Other comprehensive income",
}


def _profit_and_loss(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    """``amount`` is what the account adds to the result: an expense is below
    nought, so the total of the column is the result."""
    totals = reports.account_totals(
        db,
        scope,
        since=query.period_start,
        until=_until(query),
        closing_entries=False,
    )
    for account_class, label in _RESULT_CLASSES.items():
        for total in totals:
            if total.account_class == account_class:
                yield {
                    "group": label,
                    "code": total.code,
                    "account": total.name,
                    "amount": -total.net,
                }


def _balance_sheet(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    sheet = reports.balance_sheet(db, scope, as_of=_until(query))
    for line, amount in (
        ("Assets", sheet.assets),
        ("Liabilities", sheet.liabilities),
        ("Equity", sheet.equity),
        ("Result not yet closed", sheet.result_not_closed),
        ("Other comprehensive income", sheet.other_comprehensive_income),
        ("Difference", sheet.difference),
    ):
        yield {"line": line, "amount": amount}


def _cash_book(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    """The ledger of the accounts that count as cash, one after another."""
    return _account_ledger(db, scope, query, cash_only=True)


def _account_ledger(
    db: Session, scope: TenantScope, query: DatasetQuery, *, cash_only: bool = False
) -> Iterable[Mapping[str, object]]:
    """Each account's posted lines with its running balance (debit less credit).
    With a first day, what stood before it opens the account."""
    wanted = [PostedLedgerLine.tenant_id == scope.tenant_id]
    accounts = select(Account).where(Account.tenant_id == scope.tenant_id)
    if cash_only:
        accounts = accounts.where(Account.is_cash.is_(True))
    if code := query.filters.get("code"):
        accounts = accounts.where(Account.code == code)
    wanted.append(PostedLedgerLine.posting_date <= _until(query))
    since = query.period_start
    before: dict[object, Decimal] = {}
    if since is not None:
        before = {
            total.account_id: total.net
            for total in reports.account_totals(
                db, scope, until=since - timedelta(days=1)
            )
        }
        wanted.append(PostedLedgerLine.posting_date >= since)
    for account in db.scalars(accounts.order_by(Account.code)):
        balance = before.get(account.id, reports.ZERO)
        if balance:
            yield {
                "code": account.code,
                "date": since,
                "journal": "",
                "description": "Opening balance",
                "debit": None,
                "credit": None,
                "balance": balance,
            }
        for line in db.scalars(
            select(PostedLedgerLine)
            .where(*wanted, PostedLedgerLine.account_id == account.id)
            .order_by(PostedLedgerLine.posting_date, PostedLedgerLine.journal_number)
        ):
            balance += line.debit - line.credit
            yield {
                "code": account.code,
                "date": line.posting_date,
                "journal": line.journal_number,
                "description": line.description or "",
                "debit": line.debit,
                "credit": line.credit,
                "balance": balance,
            }


def _not_booked(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    for item in reports.unbooked(db, scope, until=_until(query)):
        if query.period_start is None or item.on >= query.period_start:
            yield {
                "what": item.what,
                "date": item.on,
                "state": item.state,
                "why": item.why,
                "amount": item.amount,
            }


def _differences(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    for item in reports.ledger_differences(db, scope):
        yield {"journal": item.journal_number, "problem": item.problem}


def _by_dimension(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    for item in reports.dimension_totals(
        db, scope, since=query.period_start, until=_until(query)
    ):
        if query.filters.get("dimension") not in (None, "", item.dimension):
            continue
        if query.filters.get("value") not in (None, "", item.value):
            continue
        yield {
            "dimension": item.dimension,
            "value": item.value,
            "code": item.code,
            "account": item.account,
            "debit": item.debit,
            "credit": item.credit,
            "net": item.debit - item.credit,
        }


def _statements(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    for row in statement_rows(db, scope, since=query.period_start, until=_until(query)):
        if any(
            query.filters.get(word) not in (None, "", row[word])
            for word in ("pack", "layout")
        ):
            continue
        yield row


def _cash_flow(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    return cash_flow_rows(db, scope, since=query.period_start, until=_until(query))


def _equity(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    return changes_in_equity(db, scope, since=query.period_start, until=_until(query))


def _management(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    return management_accounts(
        db,
        scope,
        until=_until(query),
        department=str(query.filters.get("department") or ""),
    )


def _budgets(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> Iterable[Mapping[str, object]]:
    return budget_rows(db, scope, until=_until(query))


_COMPARED = ("amount", "previous", "last_year")


_TYPES = {
    "date": ColumnType.DATE,
    "debit": ColumnType.MONEY,
    "credit": ColumnType.MONEY,
    "net": ColumnType.MONEY,
    "amount": ColumnType.MONEY,
    "previous": ColumnType.MONEY,
    "opening": ColumnType.MONEY,
    "change": ColumnType.MONEY,
    "last_year": ColumnType.MONEY,
    "budget": ColumnType.MONEY,
    "left": ColumnType.MONEY,
    "balance": ColumnType.MONEY,
    **dict.fromkeys(
        (
            "result_of_period",
            "other_income",
            "other_changes",
            "closed_over",
            "closing",
            "this_month",
            "year_to_date",
            "against_budget",
        ),
        ColumnType.MONEY,
    ),
}
_LABELS = {
    "pack": "Read together",
    "opening": "At the start",
    "previous": "Period before",
    "last_year": "A year before",
    "why": "Why not",
    "what": "What",
    "net": "Debit less credit",
    "result_of_period": "Result of the period",
    "other_income": "Other comprehensive income",
    "other_changes": "Other changes",
    "closed_over": "Moved by a year's close",
    "closing": "At the end",
    "this_month": "The month",
    "year_to_date": "Year to date",
    "budget": "Budget of the whole year",
    "against_budget": "Left of the year's budget",
    "version": "Budget version",
}


def _word(code: str, key: str, default: str) -> LocalizedText:
    return LocalizedText(f"{code}.{key}", default)


def _report(
    name: str,
    title: str,
    rows: Rows,
    columns: tuple[str, ...],
    *,
    totals: tuple[str, ...] = (),
    filters: tuple[str, ...] = (),
    dated: bool = True,
) -> tuple[Dataset, Report]:
    code = f"accounting.{name}"
    money = [c for c in columns if _TYPES.get(c) is ColumnType.MONEY]
    shown = (*columns, "currency") if money else columns
    data = Dataset(
        code=code,
        label=title,
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=dated,
        reader=_Worked(rows),
        columns=(
            SourceColumn("id", label="Id"),
            *(
                SourceColumn(
                    column,
                    type=_TYPES.get(column, ColumnType.TEXT),
                    label=_LABELS.get(column, column.capitalize()),
                )
                for column in shown
            ),
        ),
        filters=tuple(SourceFilter(item, reads=(item,)) for item in filters),
        currencies=dict.fromkeys(money, "currency"),
    )
    page = Report(
        code=f"accounting_reports.{name}",
        title=_word(code, "title", title),
        address=f"/accounting/{name.replace('_', '-')}",
        read=READ,
        data=code,
        columns=shown,
        totals=totals,
        filters=filters,
    )
    return data, page


_BUILT = (
    _report(
        "trial_balance",
        "Trial balance",
        _trial_balance,
        ("code", "account", "debit", "credit", "net"),
        totals=("debit", "credit", "net"),
    ),
    _report(
        "trial_balance_before_closing",
        "Trial balance before closing",
        _trial(False),
        ("code", "account", "debit", "credit", "net"),
        totals=("debit", "credit", "net"),
    ),
    _report(
        "profit_and_loss",
        "Profit and loss",
        _profit_and_loss,
        ("group", "code", "account", "amount"),
        totals=("amount",),
    ),
    _report("balance_sheet", "Balance sheet", _balance_sheet, ("line", "amount")),
    _report(
        "account_ledger",
        "Ledger by account",
        _account_ledger,
        ("code", "date", "journal", "description", "debit", "credit", "balance"),
        totals=("debit", "credit"),
        # The filter is by the account's code.
        filters=("code",),
    ),
    _report(
        "cash_book",
        "Cash book",
        _cash_book,
        ("code", "date", "journal", "description", "debit", "credit", "balance"),
        totals=("debit", "credit"),
        filters=("code",),
    ),
    _report(
        "not_booked",
        "Not booked",
        _not_booked,
        ("what", "date", "state", "why", "amount"),
    ),
    _report(
        "by_dimension",
        "Figures by dimension",
        _by_dimension,
        ("dimension", "value", "code", "account", "debit", "credit", "net"),
        totals=("debit", "credit", "net"),
        filters=("dimension", "value"),
    ),
    _report(
        "statements",
        "Statements",
        _statements,
        ("pack", "layout", "line", "month", "opening", "change", *_COMPARED),
        filters=("pack", "layout"),
    ),
    _report(
        "cash_flow",
        "Cash flow",
        _cash_flow,
        ("line", *_COMPARED),
    ),
    _report(
        "changes_in_equity",
        "Changes in equity",
        _equity,
        (
            "code",
            "line",
            "opening",
            "result_of_period",
            "other_income",
            "other_changes",
            "closed_over",
            "closing",
        ),
        totals=(
            "opening",
            "result_of_period",
            "other_income",
            "other_changes",
            "closed_over",
            "closing",
        ),
    ),
    _report(
        "management_accounts",
        "Management accounts",
        _management,
        (
            "department",
            "group",
            "code",
            "account",
            "this_month",
            "year_to_date",
            "last_year",
            "budget",
            "against_budget",
            "version",
        ),
        totals=(
            "this_month",
            "year_to_date",
            "last_year",
            "budget",
        ),
        filters=("department",),
    ),
    _report(
        "budget_against_actual",
        "Budget against actual",
        _budgets,
        ("year", "account", "value", "budget", "amount", "left", "version"),
    ),
    _report(
        "differences",
        "Ledger differences",
        _differences,
        ("journal", "problem"),
        dated=False,
    ),
)

DATASETS = tuple(data for data, _ in _BUILT)
PAGES = tuple(page for _, page in _BUILT)

router = APIRouter(tags=["web"])
for _page in PAGES:
    page_slot(router, _page)

SURFACE = WebSurfaceContribution(
    code="reports",
    facet="staff_admin",
    routers=(router,),
    pages=tuple(page.web_page for page in PAGES),
    navigation=tuple(
        nav_item(page, order=200 + place) for place, page in enumerate(PAGES)
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["DATASETS", "EXPORT", "PAGES", "READ", "SURFACE"]
