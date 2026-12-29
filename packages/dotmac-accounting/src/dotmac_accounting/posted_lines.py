"""The posted lines of the ledger as data: the general ledger, what came in and
what it cost over time, and what stands on each cash account.

Read with the right to the ledger's reports, by those who see all of it: a line
says what was booked, and a total booked without names stays without names. The
journal a line is in is named; who may open it is the journal's own matter.
"""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.dataset_query import (
    QueryJoin,
    asc,
    desc,
    equals,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ColumnType, Dataset
from dotmac_kernel.list_of import list_of
from dotmac_kernel.lists import FilterSpec, ListContext, list_slot
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import aliased

from dotmac_accounting.contracts import AccountClass, JournalKind
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    JournalEntry,
    PostedLedgerLine,
)

READ: Final = "accounting.report.read"
EXPORT: Final = "accounting.report.export"
CODE: Final = "accounting.posted_line"

_line: Any = PostedLedgerLine
_account: Any = Account
_journal: Any = JournalEntry
_category: Any = AccountCategory
#: The journal a line's journal takes back, when it takes one back.
_taken_back: Any = aliased(JournalEntry)

#: A closing entry, or what takes one back, is neither income nor cost.
_CLOSING: Final = or_(
    _journal.kind == JournalKind.CLOSING,
    func.coalesce(_taken_back.kind == JournalKind.CLOSING, False),
)


def _of_class(account_class: AccountClass, amount: Any) -> Any:
    return case(
        (and_(_category.account_class == account_class, ~_CLOSING), amount), else_=0
    )


def _field(name: str, expression: Any, label: str, type: Any = None) -> Any:
    return field(name, expression, label, type, label_id=f"{CODE}.{name}")


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"{CODE}.{key}", default)


POSTED_LINES: Final[Dataset] = query_dataset(
    code=CODE,
    label="General ledger",
    permission=READ,
    export_permission=EXPORT,
    model=_line,
    organisation=_line.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_line.posting_date,
    joins=(
        QueryJoin(
            _account,
            and_(
                _account.tenant_id == _line.tenant_id,
                _account.id == _line.account_id,
            ),
        ),
        QueryJoin(
            _category,
            and_(
                _category.tenant_id == _account.tenant_id,
                _category.id == _account.category_id,
            ),
        ),
        QueryJoin(
            _journal,
            and_(
                _journal.tenant_id == _line.tenant_id,
                _journal.id == _line.journal_id,
            ),
        ),
        QueryJoin(
            _taken_back,
            and_(
                _taken_back.tenant_id == _journal.tenant_id,
                _taken_back.id == _journal.reverses_journal_id,
            ),
        ),
    ),
    fields=(
        _field("id", _line.id, "Id"),
        _field("posting_date", _line.posting_date, "Date", ColumnType.DATE),
        _field("journal", _line.journal_number, "Journal"),
        _field("account_code", _line.account_code, "Account"),
        _field("account", _account.name, "Name"),
        _field("account_id", _line.account_id, "Account id"),
        _field("description", _line.description, "Description"),
        # what income and cost are worked out from
        _field("account_class", _category.account_class, "Group"),
        _field("journal_kind", _journal.kind, "Journal kind"),
        _field("taken_back_kind", _taken_back.kind, "Takes back"),
        # the company's currency
        _field("debit", _line.debit, "Debit", ColumnType.DECIMAL),
        _field("credit", _line.credit, "Credit", ColumnType.DECIMAL),
        _field(
            "net", _line.debit - _line.credit, "Debit less credit", ColumnType.DECIMAL
        ),
        _field(
            "income",
            _of_class(AccountClass.REVENUE, _line.credit - _line.debit),
            "Income",
            ColumnType.DECIMAL,
        ),
        _field(
            "cost",
            _of_class(AccountClass.EXPENSE, _line.debit - _line.credit),
            "Cost",
            ColumnType.DECIMAL,
        ),
        _field(
            "original_debit",
            _line.original_debit,
            "Debit as written",
            ColumnType.MONEY,
        ),
        _field(
            "original_credit",
            _line.original_credit,
            "Credit as written",
            ColumnType.MONEY,
        ),
        _field("currency", _line.currency_code, "Currency"),
    ),
    filters=(
        search("q", "journal", "account_code", "account", "description"),
        equals("ledger_account", "account_id"),
        equals("cash_account", "account_id"),
        equals("posting_date"),
    ),
    order=(desc("posting_date"), asc("id")),
    currencies={"original_debit": "currency", "original_credit": "currency"},
    title=("journal",),
)


def _accounts(ctx: ListContext, *wanted: Any) -> tuple[tuple[str, str], ...]:
    found = ctx.db.execute(
        select(Account.id, Account.code, Account.name)
        .where(Account.tenant_id == ctx.tenant_id, *wanted)
        .order_by(Account.code)
    )
    return tuple((str(id), f"{code} {name}") for id, code, name in found)


def ledger_accounts(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    return _accounts(ctx)


def cash_accounts(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The accounts that count as cash, each bank account's among them."""
    return _accounts(ctx, Account.is_cash.is_(True))


LEDGER_LIST: Final = list_of(
    POSTED_LINES,
    title=_word("title", "General ledger"),
    route="accounting_general_ledger",
    columns=(
        "posting_date",
        "account_code",
        "account",
        "journal",
        "description",
        "debit",
        "credit",
        "net",
        "original_debit",
        "original_credit",
        "currency",
    ),
    optional=("net", "original_debit", "original_credit", "currency"),
    filters=(
        FilterSpec(
            "ledger_account",
            _word("ledger_account", "Account"),
            options=ledger_accounts,
        ),
        FilterSpec(
            "cash_account",
            _word("cash_account", "Cash account"),
            options=cash_accounts,
        ),
        FilterSpec("posting_date", _word("posting_date", "Date"), kind="date"),
    ),
    export_permission=EXPORT,
)

router = APIRouter(tags=["web"])
list_slot(
    router,
    CODE,
    name=LEDGER_LIST.spec.route,
    path="/accounting/general-ledger",
    permission=READ,
)

SURFACE: Final = WebSurfaceContribution(
    code="ledger",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code=CODE,
            region="primary",
            label=None,
            route_name=LEDGER_LIST.spec.route,
            order=198,
            required_any_permissions=(READ,),
        ),
    ),
    pages=(WebPage(LEDGER_LIST.spec.route, _word("title", "General ledger")),),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["CODE", "LEDGER_LIST", "POSTED_LINES", "SURFACE", "cash_accounts"]
