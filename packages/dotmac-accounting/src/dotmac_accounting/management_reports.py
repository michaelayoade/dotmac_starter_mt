"""Changes in equity and the management accounts, from posted lines only."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting import reports
from dotmac_accounting.budgets import counted_on, counting, version_said
from dotmac_accounting.contracts import AccountClass
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    AccountingDimensionValue,
    FiscalYear,
)
from dotmac_accounting.statements import year_before

ZERO = Decimal(0)
_RESULT = (AccountClass.REVENUE, AccountClass.EXPENSE)
_OTHER = (AccountClass.OTHER_COMPREHENSIVE_INCOME,)
_GROUPS = {
    AccountClass.REVENUE: "Revenue",
    AccountClass.EXPENSE: "Expense",
    AccountClass.OTHER_COMPREHENSIVE_INCOME: "Other comprehensive income",
}


def changes_in_equity(
    db: Session, scope: TenantScope, *, since: date | None, until: date
) -> Iterable[Mapping[str, object]]:
    """Each part of equity from its start to its end: each equity account, the
    result not yet closed, and other comprehensive income. A year's close moves
    result into equity; it shows as that and adds up to nothing."""
    opened = (
        ()
        if since is None
        else reports.account_totals(db, scope, until=since - timedelta(days=1))
    )
    closed = reports.account_totals(db, scope, until=until)
    # the period's own lines, without the entries that close a year
    moved = reports.account_totals(
        db, scope, since=since, until=until, closing_entries=False
    )

    def held(totals: Iterable[reports.AccountTotal]) -> dict[str, Decimal]:
        return {t.code: -t.net for t in totals}

    def of(
        totals: Iterable[reports.AccountTotal], classes: Collection[AccountClass]
    ) -> Decimal:
        return -sum((t.net for t in totals if t.account_class in classes), ZERO)

    def row(
        line: str,
        code: str,
        opening: Decimal,
        closing: Decimal,
        *,
        result: Decimal = ZERO,
        other_income: Decimal = ZERO,
        other: Decimal = ZERO,
    ) -> Mapping[str, object]:
        return {
            "line": line,
            "code": code,
            "opening": opening,
            "result_of_period": result,
            "other_income": other_income,
            "other_changes": other,
            "closed_over": closing - opening - result - other_income - other,
            "closing": closing,
        }

    before, after, own = held(opened), held(closed), held(moved)
    for total in sorted(
        {
            t.code: t
            for t in (*opened, *closed, *moved)
            if t.account_class == AccountClass.EQUITY
        }.values(),
        key=lambda t: t.code,
    ):
        yield row(
            total.name,
            total.code,
            before.get(total.code, ZERO),
            after.get(total.code, ZERO),
            other=own.get(total.code, ZERO),
        )
    yield row(
        "Result not yet closed",
        "",
        of(opened, _RESULT),
        of(closed, _RESULT),
        result=of(moved, _RESULT),
    )
    yield row(
        "Other comprehensive income",
        "",
        of(opened, _OTHER),
        of(closed, _OTHER),
        other_income=of(moved, _OTHER),
    )


def _year_of(db: Session, scope: TenantScope, day: date) -> FiscalYear | None:
    return db.scalar(
        select(FiscalYear).where(
            FiscalYear.tenant_id == scope.tenant_id,
            FiscalYear.start_date <= day,
            FiscalYear.end_date >= day,
        )
    )


def _budgeted(
    db: Session,
    scope: TenantScope,
    year: FiscalYear,
    value_ids: list[UUID] | None,
    until: date,
) -> dict[UUID, Decimal]:
    """The year's budget by account: of the department chosen; else the whole
    account's where there is one, and its departments' together where not."""
    model, wanted = counting(db, scope.tenant_id, year.id, counted_on(year, until))
    if value_ids is not None:
        wanted.append(model.dimension_value_id.in_(value_ids))
    whole: dict[UUID, Decimal] = {}
    parts: dict[UUID, Decimal] = {}
    for account_id, value_id, amount in db.execute(
        select(
            model.account_id,
            model.dimension_value_id,
            func.sum(model.amount),
        )
        .where(*wanted)
        .group_by(model.account_id, model.dimension_value_id)
    ):
        if value_id is None:
            whole[account_id] = Decimal(amount)
        else:
            parts[account_id] = parts.get(account_id, ZERO) + Decimal(amount)
    return {**parts, **whole}


def _version(db: Session, scope: TenantScope, year: FiscalYear, until: date) -> str:
    return version_said(db, scope.tenant_id, year.id, counted_on(year, until))


def _budget_only(
    db: Session, scope: TenantScope, account_ids: set[UUID]
) -> dict[UUID, reports.AccountTotal]:
    if not account_ids:
        return {}
    rows = db.execute(
        select(
            Account.id,
            Account.code,
            Account.name,
            AccountCategory.account_class,
            Account.is_cash,
        )
        .join(
            AccountCategory,
            (AccountCategory.tenant_id == Account.tenant_id)
            & (AccountCategory.id == Account.category_id),
        )
        .where(Account.tenant_id == scope.tenant_id, Account.id.in_(account_ids))
    )
    return {
        row[0]: reports.AccountTotal(*row, ZERO, ZERO)
        for row in rows
        if row[3] in _GROUPS
    }


def management_accounts(
    db: Session, scope: TenantScope, *, until: date, department: str = ""
) -> Iterable[Mapping[str, object]]:
    """Revenue and expense by account: the month of the last day, the year to
    that day, the same span a year before, and the year's budget. An expense is
    below nought, its budget too. What is left of a budget is a plus for both,
    so its column has no total.
    ``department`` is the name of a dimension value."""
    year = _year_of(db, scope, until)
    started = year.start_date if year is not None else date(until.year, 1, 1)
    value_ids = (
        list(
            db.scalars(
                select(AccountingDimensionValue.id).where(
                    AccountingDimensionValue.tenant_id == scope.tenant_id,
                    AccountingDimensionValue.name == department,
                )
            )
        )
        if department
        else None
    )

    def span(since: date, to: date) -> dict[UUID, reports.AccountTotal]:
        return {
            t.account_id: t
            for t in reports.account_totals(
                db,
                scope,
                since=since,
                until=to,
                closing_entries=False,
                value_ids=value_ids,
            )
            if t.account_class in _GROUPS
        }

    month = span(max(until.replace(day=1), started), until)
    to_date = span(started, until)
    since_then, until_then = year_before(started, until)
    assert since_then is not None
    last_year = span(since_then, until_then)
    budgets = {} if year is None else _budgeted(db, scope, year, value_ids, until)
    version = "" if year is None else _version(db, scope, year, until)
    accounts = {**last_year, **to_date, **month}
    # a budget with nothing posted is still a line, and is in the total
    accounts.update(_budget_only(db, scope, set(budgets) - set(accounts)))
    for account_class, group in _GROUPS.items():
        for total in sorted(accounts.values(), key=lambda t: t.code):
            if total.account_class != account_class:
                continue
            key = total.account_id
            now = -to_date[key].net if key in to_date else ZERO
            budget = budgets.get(key)
            spending = account_class == AccountClass.EXPENSE
            if budget is not None and spending:
                budget = -budget
            # what is left reads as a plus, for spending too
            left = None if budget is None else budget - now
            yield {
                "department": department,
                "group": group,
                "code": total.code,
                "account": total.name,
                "this_month": -month[key].net if key in month else ZERO,
                "year_to_date": now,
                "last_year": -last_year[key].net if key in last_year else ZERO,
                "budget": budget,
                "against_budget": -left if spending and left is not None else left,
                "version": version,
            }


__all__ = ["changes_in_equity", "management_accounts"]
