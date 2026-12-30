"""Budgets by year, account and department, and the check of a new request.

What counts as used is what is booked in the year. A request approved and not
yet booked is not counted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.budgets import Asked, OverBudget, bind_budgets
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting import reports
from dotmac_accounting.ledger_settings import OVER_BUDGET
from dotmac_accounting.models import (
    Account,
    AccountingDimension,
    AccountingDimensionValue,
    Budget,
    BudgetApproval,
    BudgetFigure,
    FiscalYear,
    PostedLedgerDimension,
    PostedLedgerLine,
)


def _used(
    db: Session,
    tenant_id: UUID,
    year: FiscalYear,
    accounts: Iterable[UUID],
    value_id: UUID | None,
) -> Decimal:
    wanted = [
        PostedLedgerLine.tenant_id == tenant_id,
        PostedLedgerLine.account_id.in_(list(accounts)),
        PostedLedgerLine.posting_date >= year.start_date,
        PostedLedgerLine.posting_date <= year.end_date,
        PostedLedgerLine.journal_id.not_in(reports._closing_journals(tenant_id)),
    ]
    if value_id is not None:
        wanted.append(
            PostedLedgerLine.id.in_(
                select(PostedLedgerDimension.ledger_line_id).where(
                    PostedLedgerDimension.tenant_id == tenant_id,
                    PostedLedgerDimension.dimension_value_id == value_id,
                )
            )
        )
    debit, credit = db.execute(
        select(
            func.coalesce(func.sum(PostedLedgerLine.debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.credit), 0),
        ).where(*wanted)
    ).one()
    return Decimal(debit) - Decimal(credit)


def _values(
    db: Session, tenant_id: UUID, records: tuple[tuple[str, UUID], ...]
) -> list[UUID]:
    out = []
    for kind, record_id in records:
        out += db.scalars(
            select(AccountingDimensionValue.id)
            .join(
                AccountingDimension,
                AccountingDimension.id == AccountingDimensionValue.dimension_id,
            )
            .where(
                AccountingDimensionValue.tenant_id == tenant_id,
                AccountingDimensionValue.record_id == record_id,
                AccountingDimension.record_kind == kind,
            )
        ).all()
    return out


def counted_on(year: FiscalYear, day: date) -> date:
    """The day whose approved version a month compares with: its last one, in
    the year."""
    following = day.replace(day=28) + timedelta(days=4)
    return min(following - timedelta(days=following.day), year.end_date)


def _approval(
    db: Session, tenant_id: UUID, year_id: UUID, on: date
) -> BudgetApproval | None:
    """The highest version that counts on that day."""
    return db.scalar(
        select(BudgetApproval)
        .where(
            BudgetApproval.tenant_id == tenant_id,
            BudgetApproval.fiscal_year_id == year_id,
            BudgetApproval.counts_from <= on,
        )
        .order_by(BudgetApproval.version.desc())
        .limit(1)
    )


def counting(
    db: Session, tenant_id: UUID, year_id: UUID, on: date
) -> tuple[Any, list[Any]]:
    """The figures that count for a year on a day, as ``(model, conditions)``:
    the approved version in force; before any approval, the budget as it stands."""
    approval = _approval(db, tenant_id, year_id, on)
    if approval is None:
        return Budget, [
            Budget.tenant_id == tenant_id,
            Budget.fiscal_year_id == year_id,
            Budget.removed.is_(False),
        ]
    return BudgetFigure, [
        BudgetFigure.tenant_id == tenant_id,
        BudgetFigure.approval_id == approval.id,
    ]


def version_said(db: Session, tenant_id: UUID, year_id: UUID, on: date) -> str:
    """Which figures a report compared with, and whether they were set back."""
    approval = _approval(db, tenant_id, year_id, on)
    if approval is None:
        return "Not approved"
    said = f"{approval.version}, from {approval.counts_from.isoformat()}"
    if approval.version == 1:  # it counts from before it was given
        day = company_day(db, tenant_id, approval.approved_at)
        said = f"{said}, approved {day.isoformat()}"
    return f"{said}, set back" if approval.set_back else said


def standing(
    db: Session, tenant_id: UUID, asked: Asked
) -> tuple[Decimal, Decimal] | None:
    """(budget, used) of what this request draws on; None: no budget covers it.

    With an account: that account's budget for the department, or the whole
    account's. Without one: all of the department's budgets."""
    year = db.scalar(
        select(FiscalYear).where(
            FiscalYear.tenant_id == tenant_id,
            FiscalYear.start_date <= asked.day,
            FiscalYear.end_date >= asked.day,
        )
    )
    if year is None:
        return None
    model, conditions = counting(db, tenant_id, year.id, counted_on(year, asked.day))
    mine = select(model).where(*conditions)
    if asked.account_id is not None:
        mine = mine.where(model.account_id == asked.account_id)
    values = _values(db, tenant_id, asked.records)
    rows = db.scalars(mine.where(model.dimension_value_id.in_(values))).all()
    value_id = values[0] if rows else None
    if not rows and asked.account_id is not None:
        rows = db.scalars(mine.where(model.dimension_value_id.is_(None))).all()
    if not rows:
        return None
    used = _used(db, tenant_id, year, {row.account_id for row in rows}, value_id)
    return sum((row.amount for row in rows), Decimal(0)), used


def check(db: Session, tenant_id: UUID, asked: Sequence[Asked]) -> str:
    """ "" when within budget, else the warning; refused when the setting says."""
    together: dict[tuple[date, UUID | None, tuple], Decimal] = {}
    for item in asked:
        key = (item.day, item.account_id, item.records)
        together[key] = together.get(key, Decimal(0)) + item.amount
    over = []
    for (day, account_id, records), amount in together.items():
        found = standing(db, tenant_id, Asked(day, amount, account_id, records))
        if found is not None and found[1] + amount > found[0]:
            over.append(
                f"Over budget by {found[1] + amount - found[0]:.2f} of {found[0]:.2f}."
            )
    if not over:
        return ""
    said = " ".join(over)
    mode = resolve_strict(db, OVER_BUDGET, scope=SettingScope.tenant(tenant_id))
    if mode == "refuse":
        raise OverBudget(said)
    return said


def left(db: Session, tenant_id: UUID, asked: Sequence[Asked]) -> Decimal | None:
    together: dict[tuple[date, UUID | None, tuple], Decimal] = {}
    for item in asked:
        key = (item.day, item.account_id, item.records)
        together[key] = together.get(key, Decimal(0)) + item.amount
    rest = []
    for (day, account_id, records), amount in together.items():
        found = standing(db, tenant_id, Asked(day, amount, account_id, records))
        if found is not None:
            rest.append(found[0] - found[1] - amount)
    return min(rest) if rest else None


bind_budgets(check, left, read="accounting.budget.read")


def budget_rows(
    db: Session, scope: TenantScope, *, until: date
) -> Iterable[Mapping[str, object]]:
    years = db.scalars(
        select(FiscalYear)
        .where(FiscalYear.tenant_id == scope.tenant_id, FiscalYear.start_date <= until)
        .order_by(FiscalYear.start_date)
    ).all()
    for year in years:
        on = counted_on(year, until)
        model, conditions = counting(db, scope.tenant_id, year.id, on)
        version = version_said(db, scope.tenant_id, year.id, on)
        rows = db.execute(
            select(model, Account, AccountingDimensionValue.name)
            .join(Account, Account.id == model.account_id)
            .outerjoin(
                AccountingDimensionValue,
                AccountingDimensionValue.id == model.dimension_value_id,
            )
            .where(*conditions)
            .order_by(Account.code)
        ).all()
        for budget, account, value in rows:
            used = _used(
                db, scope.tenant_id, year, [account.id], budget.dimension_value_id
            )
            yield {
                "year": year.name,
                "account": f"{account.code} {account.name}",
                "value": value or "",
                "budget": budget.amount,
                "amount": used,
                "left": budget.amount - used,
                "version": version,
            }


def create_budget(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    value_id = values.get("dimension_value_id")
    if values["amount"] < 0:
        raise ConflictError("A budget is not below nought.", code="blocked")
    held = ctx.db.scalar(
        select(Budget).where(
            Budget.tenant_id == ctx.tenant_id,
            Budget.fiscal_year_id == values["fiscal_year_id"],
            Budget.account_id == values["account_id"],
            Budget.dimension_value_id.is_(None)
            if value_id is None
            else Budget.dimension_value_id == value_id,
        )
    )
    if held is not None:
        if not held.removed:
            raise ConflictError("There is a budget for this already.", code="blocked")
        held.removed, held.amount = False, values["amount"]
        ctx.db.flush()
        return held.id
    row = Budget(
        id=record_id,
        tenant_id=ctx.tenant_id,
        fiscal_year_id=values["fiscal_year_id"],
        account_id=values["account_id"],
        dimension_value_id=value_id,
        amount=values["amount"],
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def _line(ctx: ListContext, record_id: str) -> Budget:
    row = ctx.db.get(Budget, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("Choose a budget.", code="blocked")
    return row


def remove_budget(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """Out of the working budget. An approved year changes only when its budget
    is approved again."""
    row = _line(ctx, record_id)
    if row.removed:
        raise ConflictError("It is taken out already.", code="blocked")
    row.removed = True
    ctx.db.flush()


def put_budget_back(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    row = _line(ctx, record_id)
    if not row.removed:
        raise ConflictError("It was not taken out.", code="blocked")
    row.removed = False
    ctx.db.flush()


def approve_budget(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """The year's budget as it stands becomes the next approved version. The
    first counts from the year's first day; a later one from today, unless a day
    is given. Earlier months keep their version unless that day is earlier."""
    year = ctx.db.get(FiscalYear, UUID(str(record_id)), with_for_update=True)
    if year is None or year.tenant_id != ctx.tenant_id:
        raise ConflictError("Choose a fiscal year.", code="blocked")
    rows = ctx.db.scalars(
        select(Budget)
        .where(
            Budget.tenant_id == ctx.tenant_id,
            Budget.fiscal_year_id == year.id,
            Budget.removed.is_(False),
        )
        .order_by(Budget.account_id, Budget.dimension_value_id)
        .with_for_update()
    ).all()
    last = ctx.db.scalar(
        select(BudgetApproval)
        .where(
            BudgetApproval.tenant_id == ctx.tenant_id,
            BudgetApproval.fiscal_year_id == year.id,
        )
        .order_by(BudgetApproval.version.desc())
        .limit(1)
    )
    if last is None and not rows:
        raise ConflictError("There is no budget to approve.", code="blocked")
    given = values.get("counts_from")
    if isinstance(given, str):
        given = date.fromisoformat(given) if given else None
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if last is None:
        if given not in (None, year.start_date):
            raise ConflictError(
                "The first approved budget counts from the year's first day.",
                code="blocked",
            )
        counts_from, set_back = year.start_date, False
    else:
        if given is None and today > year.end_date:
            raise ConflictError(
                "This year is over: say the day it counts from.", code="blocked"
            )
        counts_from = given or max(today, year.start_date)
        if not year.start_date <= counts_from <= year.end_date:
            raise ConflictError("Choose a day in this year.", code="blocked")
        set_back = counts_from < today
        later = ctx.db.scalar(
            select(BudgetApproval)
            .where(
                BudgetApproval.tenant_id == ctx.tenant_id,
                BudgetApproval.fiscal_year_id == year.id,
                BudgetApproval.counts_from > counts_from,
            )
            .order_by(BudgetApproval.version.desc())
            .limit(1)
        )
        # a version meant for later would never count: somebody has to say so
        if given is None and later is not None:
            raise ConflictError(
                f"Version {later.version} counts from "
                f"{later.counts_from.isoformat()} and this would replace it: say "
                "the day it counts from.",
                code="blocked",
            )
    if last is not None:
        approved = ctx.db.scalars(
            select(BudgetFigure).where(
                BudgetFigure.tenant_id == ctx.tenant_id,
                BudgetFigure.approval_id == last.id,
            )
        ).all()
        # the same figures may be approved again only to count from another day
        if _figures(rows) == _figures(approved) and given in (None, last.counts_from):
            raise ConflictError(
                "Nothing changed since the last approval.", code="blocked"
            )
    approval = BudgetApproval(
        tenant_id=ctx.tenant_id,
        fiscal_year_id=year.id,
        version=1 if last is None else last.version + 1,
        approved_at=ctx.now,
        approved_by=ctx.actor_id,
        counts_from=counts_from,
        set_back=set_back,
    )
    ctx.db.add(approval)
    ctx.db.flush()
    ctx.db.add_all(
        BudgetFigure(
            tenant_id=ctx.tenant_id,
            approval_id=approval.id,
            line=number,
            account_id=row.account_id,
            dimension_value_id=row.dimension_value_id,
            amount=row.amount,
        )
        for number, row in enumerate(rows, start=1)
    )
    ctx.db.flush()


def _figures(rows: Sequence[Any]) -> set[tuple[UUID, UUID | None, Decimal]]:
    return {(x.account_id, x.dimension_value_id, x.amount) for x in rows}


__all__ = [
    "approve_budget",
    "budget_rows",
    "check",
    "counted_on",
    "counting",
    "create_budget",
    "put_budget_back",
    "remove_budget",
    "standing",
    "version_said",
]
