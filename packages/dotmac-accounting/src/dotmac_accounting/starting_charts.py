"""Charts of accounts a new company may start with: declared data.

Picked once on the list of accounts, then changed like any other account. A
line of a chart is ``(code, name)``; a category is its accounts' group.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext, SaidRefusal
from dotmac_kernel.record_kind import ActionField, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountClass,
    AccountingError,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    NormalBalance,
)
from dotmac_accounting.models import Account, AccountCategory, PostedLedgerLine


@dataclass(frozen=True, slots=True)
class Category:
    code: str
    name: str
    account_class: AccountClass
    accounts: tuple[tuple[str, str], ...]
    #: These accounts count as cash.
    cash: bool = False


_A, _L, _E, _I, _X = (
    AccountClass.ASSET,
    AccountClass.LIABILITY,
    AccountClass.EQUITY,
    AccountClass.REVENUE,
    AccountClass.EXPENSE,
)
_DEBIT = (_A, _X)

_HELD = (
    Category("CASH", "Cash and bank", _A, (("1000", "Cash"), ("1010", "Bank")), True),
    Category(
        "RECEIVABLE",
        "Owed to us",
        _A,
        (("1100", "Trade receivables"), ("1150", "Tax to get back")),
    ),
    Category(
        "FIXED",
        "Property and equipment",
        _A,
        (("1500", "Equipment"), ("1590", "Depreciation to date")),
    ),
    Category(
        "PAYABLE",
        "Owed by us",
        _L,
        (
            ("2000", "Trade payables"),
            ("2050", "Money customers paid ahead"),
            ("2100", "Taxes owed"),
            ("2150", "Pay owed"),
            ("2200", "Loans"),
        ),
    ),
    Category(
        "EQUITY",
        "Owners' money",
        _E,
        (
            ("3000", "Capital"),
            ("3100", "Retained earnings"),
            ("3900", "Opening balances"),
        ),
    ),
)
_SPENT = Category(
    "OVERHEADS",
    "Running costs",
    _X,
    (
        ("6000", "Salaries"),
        ("6100", "Rent"),
        ("6200", "Utilities"),
        ("6300", "Transport"),
        ("6400", "Bank charges"),
        ("6500", "Depreciation"),
        ("6600", "Exchange differences"),
        ("6900", "Other costs"),
    ),
)

#: code -> (what the person picks, its categories)
CHARTS: dict[str, tuple[str, tuple[Category, ...]]] = {
    "services": (
        "A company that sells services",
        (
            *_HELD,
            Category("REVENUE", "Sales", _I, (("4000", "Service income"),)),
            Category("DIRECT", "Cost of sales", _X, (("5000", "Cost of service"),)),
            _SPENT,
        ),
    ),
    "trading": (
        "A company that buys and sells goods",
        (
            *_HELD,
            Category("STOCK", "Stock", _A, (("1200", "Goods for sale"),)),
            Category("REVENUE", "Sales", _I, (("4000", "Sales of goods"),)),
            Category("DIRECT", "Cost of sales", _X, (("5000", "Cost of goods sold"),)),
            _SPENT,
        ),
    ),
}

_HAS_POSTINGS = "Something is already posted: add accounts one by one."
_NOTHING = "Every account of this chart is already there."
_CLASH = "A category of this chart is already there under another group."


def start_with(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """The chart's categories and accounts that are not there yet, by code."""
    chosen = CHARTS.get(str(values.get("chart") or ""))
    if chosen is None:
        raise SaidRefusal("Choose a chart.")
    if not ctx.can("accounting.account_category.change"):
        raise SaidRefusal("You may not make account categories.")
    tenant_id, scope = ctx.tenant_id, TenantScope(ctx.tenant_id)
    posted = select(PostedLedgerLine.id).where(PostedLedgerLine.tenant_id == tenant_id)
    if ctx.db.scalar(posted.limit(1)) is not None:
        raise SaidRefusal(_HAS_POSTINGS)
    categories = {
        row.code: row
        for row in ctx.db.scalars(
            select(AccountCategory).where(AccountCategory.tenant_id == tenant_id)
        )
    }
    there = set(
        ctx.db.scalars(select(Account.code).where(Account.tenant_id == tenant_id))
    )
    first: UUID | None = None
    try:
        for said in chosen[1]:
            category = categories.get(said.code)
            if category is None:
                category = service.create_account_category(
                    ctx.db,
                    scope=scope,
                    command=CreateAccountCategory(
                        said.code, said.name, said.account_class
                    ),
                )
                categories[said.code] = category
            elif category.account_class != said.account_class:
                raise SaidRefusal(_CLASH)
            for code, name in said.accounts:
                if code in there:
                    continue
                account = service.create_account(
                    ctx.db,
                    scope=scope,
                    command=CreateAccount(
                        code=code,
                        name=name,
                        category_id=category.id,
                        kind=AccountKind.POSTING,
                        normal_balance=NormalBalance.DEBIT
                        if said.account_class in _DEBIT
                        else NormalBalance.CREDIT,
                        is_cash=said.cash,
                    ),
                )
                there.add(code)
                first = first or account.id
    except AccountingError as exc:
        raise SaidRefusal(str(exc)) from exc
    if first is None:
        raise SaidRefusal(_NOTHING)
    return first


STARTING_CHART = action(
    "starting_chart",
    LocalizedText("accounting.starting_chart", "Start with a chart"),
    "accounting.account.change",
    start_with,
    ask=(
        ActionField(
            "chart",
            LocalizedText("accounting.field.chart", "Chart"),
            kind="select",
            required=True,
            options=tuple(
                (code, LocalizedText(f"accounting.chart.{code}", label))
                for code, (label, _) in CHARTS.items()
            ),
        ),
    ),
    on="list",
)

__all__ = ["CHARTS", "STARTING_CHART", "Category"]
