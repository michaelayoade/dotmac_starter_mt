"""Five figures of a period for a return: revenue, operating costs, assets,
liabilities and equity, in the company's currency, from the posted ledger.

Totals of the whole company only. A period counts only when its months are
closed, extra months for corrections among them, and no figure is given while
the books don't agree. A class nothing was posted in has no line, so its figure
is "nothing", never a nought.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.display import company_currency
from dotmac_kernel.measures import Measure
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import AccountClass, PeriodStatus
from dotmac_accounting.models import FiscalPeriod
from dotmac_accounting.reports import account_totals, balance_sheet

_CODE: Final = "accounting.return_figures"
_RIGHT: Final = "accounting.report.read"
_CLOSED: Final = frozenset({PeriodStatus.SOFT_CLOSED, PeriodStatus.LOCKED})
_FIGURES: Final = ("revenue", "operating_costs", "assets", "liabilities", "equity")


def _require_closed(db: Session, tenant_id: UUID, first: date, last: date) -> None:
    """Every day of the period lies in a month that is closed now. An extra
    month for corrections is one of them: it holds days of its own, and while it
    is not closed the period can still change."""
    months = db.execute(
        select(
            FiscalPeriod.start_date,
            FiscalPeriod.end_date,
            FiscalPeriod.status,
            FiscalPeriod.is_adjustment,
        )
        .where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.end_date >= first,
            FiscalPeriod.start_date <= last,
        )
        .order_by(FiscalPeriod.start_date)
    ).all()
    day = first
    for start, end, status, extra in months:
        if PeriodStatus(status) == PeriodStatus.REOPENED:
            raise QueryRefused("being changed: a month of the period is open again")
        if extra and PeriodStatus(status) not in _CLOSED:
            raise QueryRefused(
                "corrections are still open: an extra month is not closed"
            )
        if start > day or PeriodStatus(status) not in _CLOSED:
            break
        day = end + timedelta(days=1)
    if day <= last:
        raise QueryRefused("the books of this period are not closed")


def _amounts(
    db: Session, scope: TenantScope, first: date, last: date
) -> Iterable[tuple[str, Decimal]]:
    sheet = balance_sheet(db, scope, as_of=last)
    if sheet.difference:
        raise QueryRefused("left out: the books don't agree")
    period = account_totals(db, scope, since=first, until=last, closing_entries=False)
    to_date = account_totals(db, scope, until=last)

    def net(totals: Any, *classes: AccountClass) -> Decimal | None:
        found = [t.net for t in totals if t.account_class in classes]
        return sum(found, Decimal(0)) if found else None

    revenue = net(period, AccountClass.REVENUE)
    if revenue is not None:
        yield "revenue", -revenue
    costs = net(period, AccountClass.EXPENSE)
    if costs is not None:
        yield "operating_costs", costs
    if net(to_date, AccountClass.ASSET) is not None:
        yield "assets", sheet.assets
    if net(to_date, AccountClass.LIABILITY) is not None:
        yield "liabilities", sheet.liabilities
    held = (
        AccountClass.EQUITY,
        AccountClass.REVENUE,
        AccountClass.EXPENSE,
        AccountClass.OTHER_COMPREHENSIVE_INCOME,
    )
    if net(to_date, *held) is not None:
        yield (
            "equity",
            sheet.equity + sheet.result_not_closed + sheet.other_comprehensive_income,
        )


class _Reader:
    def _rows(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, Any]]:
        first, last = query.period_start, query.period_end
        if first is None or last is None:
            raise QueryRefused("choose a period")
        _require_closed(db, scope.tenant_id, first, last)
        currency = company_currency(db, scope.tenant_id)
        wanted = query.filters.get("figure")
        rows = [
            {
                "id": name,
                "at": last,
                "record_kind": "",
                "record": "",
                "figure": name,
                "amount": amount,
                "currency": currency,
            }
            for name, amount in _amounts(db, scope, first, last)
            if not wanted or name == wanted
        ]
        return sorted(rows, key=lambda row: row["id"])

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._rows(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = self._rows(db, scope, query)
        if query.after is not None:
            found = [row for row in found if row["id"] > query.after]
        rows = found[: query.limit]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


DATA: Final = Dataset(
    code=_CODE,
    label="Figures of a period for a return",
    permission=_RIGHT,
    export_permission="accounting.report.export",
    reader=_Reader(),
    key="id",
    order=("id",),
    dated=True,
    columns=(
        SourceColumn("id", label="Id"),
        SourceColumn("at", type=ColumnType.DATE, label="As of"),
        SourceColumn("record_kind", label="Kind"),
        SourceColumn("record", label="Record"),
        SourceColumn("figure", label="Figure"),
        SourceColumn("amount", type=ColumnType.DECIMAL, label="Amount"),
        SourceColumn("currency", label="Currency"),
    ),
    filters=(SourceFilter("figure", values=_FIGURES, reads=("figure",)),),
)


def _measure(name: str, label: str, meaning: str) -> Measure:
    return Measure(
        f"accounting.{name}",
        label,
        meaning,
        _CODE,
        "sum",
        "money",
        None,
        value="amount",
        person="",
        team="",
        where={"figure": name},
        currency="currency",
    )


_POSTED: Final = "From the posted ledger of a closed period, company currency."

MEASURES: Final = (
    _measure("revenue", "Revenue", f"Revenue of the period. {_POSTED}"),
    _measure(
        "operating_costs",
        "Operating costs",
        f"All expense of the period, staff cost inside it. {_POSTED}",
    ),
    _measure("assets", "Assets", f"Assets at the end of the period. {_POSTED}"),
    _measure(
        "liabilities",
        "Liabilities",
        f"Liabilities at the end of the period. {_POSTED}",
    ),
    _measure(
        "equity",
        "Equity",
        "Equity at the end of the period, with the result not yet closed and "
        f"other comprehensive income. {_POSTED}",
    ),
)

__all__ = ["DATA", "MEASURES"]
