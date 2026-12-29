"""A company that can book: its currency, open months, accounts and rules.

Set up by the pages a company uses: New year, open each month, New class, New
account, and the account's own buttons.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    NormalBalance,
)
from dotmac_accounting.models import FiscalPeriod
from dotmac_kernel.display import COMPANY_CURRENCY
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.journey import Held, Step, act, carry_out, make
from tests.scenarios.people import Cast

CURRENCY = "NGN"

_CLASSES = {
    "asset": (AccountClass.ASSET, NormalBalance.DEBIT),
    "owed": (AccountClass.LIABILITY, NormalBalance.CREDIT),
    "income": (AccountClass.REVENUE, NormalBalance.CREDIT),
    "cost": (AccountClass.EXPENSE, NormalBalance.DEBIT),
}

# role -> (account code, class)
_ROLES = {
    "receivable": ("1200", "asset"),
    "customer_credit": ("2200", "owed"),
    "prepaid_funding": ("2210", "owed"),
    "revenue": ("4000", "income"),
    "sales_discount": ("4100", "income"),
    "cash": ("1000", "asset"),
    "non_cash_credit_cost": ("6100", "cost"),
}

#: Roles whose line names what it is for: one account for every value.
_KEYED = {
    "revenue": ("revenue_class", "unkeyed_reason"),
    "sales_discount": ("revenue_class", "unkeyed_reason"),
    "cash": ("destination", "source"),
}


class _NoTaxKeys:
    def is_known_tax_key(self, db: object, tenant_id: object, value: str) -> bool:
        return False


#: Who sets the books up when a walk hires them: the year, months, classes and
#: what each account is used for are the head of finance's, accounts the
#: accountant's.
HEAD = ("head of finance", "head_of_finance")
ACCOUNTANT = ("accountant", "accountant")


def open_books(ctx: ListContext, held: Held, key: str) -> None:
    """The currency's setting, a year and its months, the classes, the accounts
    and what billing books on each: every one by the page a company uses."""
    if "books" in held.ids:
        return
    _year_and_classes(ctx, held, key)
    _accounts(ctx, held, key)
    _uses(ctx, held, key)
    held.ids["books"] = "open"


def closing_day() -> date:
    """The 15th of a month that is over and that can be closed and locked: last
    month. In January that is November: December ends its year, and is not locked
    before the year is closed."""
    first = datetime.now(UTC).date().replace(day=1)
    if first.month == 1:
        first = first.replace(year=first.year - 1, month=12)
    return (first - timedelta(days=1)).replace(day=15)


def open_books_hired(cast: Cast, held: Held, key: str) -> None:
    """The same, each page pressed by somebody hired with a role that has it."""
    if "books" in held.ids:
        return
    with cast.acting(*HEAD) as ctx:
        _year_and_classes(ctx, held, key)
    with cast.acting(*ACCOUNTANT) as ctx:
        _accounts(ctx, held, key)
    with cast.acting(*HEAD) as ctx:
        _uses(ctx, held, key)
    held.ids["books"] = "open"


def _year_and_classes(ctx: ListContext, held: Held, key: str) -> None:
    upsert_by_key(
        ctx.db,
        SettingDomain.display,
        COMPANY_CURRENCY.key,
        CURRENCY,
        tenant_id=ctx.tenant_id,
    )
    today = ctx.now.date()
    # walks book on days of last month: in January those are last year's
    if today.month == 1:
        open_year(ctx, held, today.year - 1, key)
    open_year(ctx, held, today.year, key)
    for name, (kind, _) in _CLASSES.items():
        make(
            ctx,
            held,
            f"{key}:class:{name}",
            f"category:{name}",
            "account_category",
            given={"code": name, "name": name, "account_class": kind.value},
        )


def open_year(ctx: ListContext, held: Held, year: int, key: str) -> None:
    """A year by the New year page and each of its months opened. Once: a walk
    that steps into another year asks for it by the day it steps to."""
    name = f"books:year:{year}"
    if name in held.ids:
        return
    made = make(
        ctx,
        held,
        f"{key}:{name}",
        name,
        "fiscal_year",
        given={
            "code": f"Y{year}",
            "name": f"Year {year}",
            "start_date": date(year, 1, 1).isoformat(),
            "end_date": date(year, 12, 31).isoformat(),
        },
    )
    months = ctx.db.scalars(
        select(FiscalPeriod.id)
        .where(
            FiscalPeriod.tenant_id == ctx.tenant_id,
            FiscalPeriod.fiscal_year_id == UUID(made),
        )
        .order_by(FiscalPeriod.period_number)
    ).all()
    assert len(months) == 12, "the year was not made with its months"
    for month in months:
        carry_out(ctx, FiscalPeriod, "open", month, key=f"{key}:{month}")


def open_ahead(ctx: ListContext, held: Held, days: int, key: str) -> None:
    """The year of the day ``days`` from now is open: a walk that charges or
    books then crosses a year's end late in the year."""
    open_year(ctx, held, (ctx.now + timedelta(days=days)).year, key)


def _accounts(ctx: ListContext, held: Held, key: str) -> None:
    for role, (code, group) in _ROLES.items():
        _new_account(
            ctx, held, f"{key}:account:{role}", f"account:{role}", code, role, group
        )
        if role == "cash":
            _counts_as_cash(ctx, held, f"{key}:cash", f"account:{role}")


def _uses(ctx: ListContext, held: Held, key: str) -> None:
    for role in _ROLES:
        # a bank is named one by one; "any" answers only where a line has a source
        mapped = ("source",) if role == "cash" else _KEYED.get(role, ("",))
        if role == "non_cash_credit_cost":
            mapped = ("category",)
        for part in mapped:
            use_for(
                ctx, held, f"{key}:use:{role}:{part}", f"account:{role}", role, part
            )


def _new_account(
    ctx: ListContext,
    held: Held,
    key: str,
    name: str,
    code: str,
    said: str,
    group: str,
) -> str:
    return make(
        ctx,
        held,
        key,
        name,
        "account",
        given={
            "category_id": held.ids[f"category:{group}"],
            "code": code,
            "name": said,
            "kind": AccountKind.POSTING.value,
            "normal_balance": _CLASSES[group][1].value,
            "parent_id": "",
        },
    )


def _counts_as_cash(ctx: ListContext, held: Held, key: str, name: str) -> None:
    act(ctx, held, key, name, "account", "cash", values={"counts": "yes"})


def use_for(
    ctx: ListContext,
    held: Held,
    key: str,
    name: str,
    role: str,
    part: str,
    value: str = "",
    *,
    of: str = "billing",
) -> None:
    """ "Use for" on the account's page: what ``of`` books on it."""
    act(
        ctx,
        held,
        key,
        name,
        "account",
        "use_for",
        values={"use": f"role|{of}|{role}|{part}", "value": value, "why": ""},
    )


def book_sale_vat(ctx: ListContext, held: Held, code: str, key: str) -> None:
    """The account VAT on a sale is owed in, by the tax code's word."""
    open_account(ctx, held, "vat_due", "owed")
    use_for(
        ctx,
        held,
        f"{key}:vat",
        "own:vat_due",
        "output_tax_settled",
        "tax_code_id",
        code,
    )


def book_withholding(ctx: ListContext, held: Held, code: str, key: str) -> None:
    """The account tax a customer keeps back is booked to, by the tax code's
    word. The account is opened first by somebody who may, where the one who
    says what it is for may not."""
    open_account(ctx, held, "withholding", "asset")
    use_for(
        ctx,
        held,
        f"{key}:withholding",
        "own:withholding",
        "withholding_receivable",
        "tax_code_id",
        code,
    )


def book_pay_back(ctx: ListContext, held: Held, key: str) -> None:
    """The account money is owed on once a customer has asked for it back and
    until the bank has paid it."""
    open_account(ctx, held, "to_be_paid_back", "owed")
    use_for(
        ctx,
        held,
        f"{key}:paid_back",
        "own:to_be_paid_back",
        "to_be_paid_back",
        "",
    )


def open_account(
    ctx: ListContext, held: Held, name: str, group: str, code: str = ""
) -> str:
    """An account of the ledger by its New page. ``code``: where a walk names
    the account by it."""
    if f"own:{name}" not in held.ids:
        _new_account(
            ctx,
            held,
            f"walk:{held.run}:own:{name}",
            f"own:{name}",
            code or f"9{len(held.ids):03d}",
            name,
            group,
        )
        if name == "bank":
            _counts_as_cash(ctx, held, f"walk:{held.run}:own:{name}:cash", "own:bank")
    return held.ids[f"own:{name}"]


BOOKS = Step(
    "books",
    ("account",),
    open_books,
    rights=roles.BOOKKEEPING,
)
