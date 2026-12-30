"""Tax withheld from us, on the shared report page: its own list, in no return.

Rows are worked out from the determinations at the moment of asking.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetQuery,
    SourceColumn,
)
from dotmac_kernel.page_types import Report, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.models import TaxJurisdiction
from dotmac_tax.registers import Filed, Liability, Rows
from dotmac_tax.service import list_withheld_from_us

WITHHELD_POINT = "tax.withheld"
#: Who keeps the yearly figures of assets (``rows(db, tenant_id, first, last)``).
ASSET_YEARS_POINT = "tax.asset_years"
READ = "tax.report.read"
EXPORT = "tax.report.export"


class _AssetYears(Rows):
    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        try:
            found = active_contributions(ASSET_YEARS_POINT)
        except ContributionError:
            return []
        out: list[dict[str, object]] = []
        for entry in found:
            keeper = getattr(entry, "target", None)
            if keeper is None:
                continue
            for row in keeper.rows(
                db,
                scope.tenant_id,
                query.period_start or date.min,
                query.period_end or query.moment.astimezone(query.zone).date(),
            ):
                out.append({"id": f"{len(out):07d}", **row})
        return out


def _claims() -> Any:
    """Who knows what was recorded as withheld; without one, nothing is shown."""
    try:
        found = active_contributions(WITHHELD_POINT)
    except ContributionError:
        return None
    for entry in found:
        target = getattr(entry, "target", None)
        if target is not None:
            return target
    return None


class _Withheld(Rows):
    def _all(
        self, db: Session, scope: TenantScope, query: DatasetQuery
    ) -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        claims = _claims()
        places = db.scalars(
            select(TaxJurisdiction)
            .where(TaxJurisdiction.tenant_id == scope.tenant_id)
            .order_by(TaxJurisdiction.code)
        ).all()
        for place in places:
            found = list_withheld_from_us(
                db,
                tenant_id=scope.tenant_id,
                jurisdiction_id=place.id,
                period_start=query.period_start or date.min,
                period_end=query.period_end
                or query.moment.astimezone(query.zone).date(),
            )
            claimed = (
                {}
                if claims is None or not found
                else claims.withheld(
                    db,
                    scope.tenant_id,
                    tuple(item.determination_set_id for item in found),
                )
            )
            for item in found:
                out.append(
                    {
                        "id": f"{len(out):07d}",
                        "date": item.occurred_on,
                        "jurisdiction": place.name,
                        "document": item.source_ref,
                        "expected": item.tax_amount.amount,
                        "withheld": claimed.get(item.determination_set_id),
                        "currency": item.tax_amount.currency.code,
                    }
                )
        return out


_CODE = "tax.withheld_from_us"
_SHOWN = ("date", "jurisdiction", "document", "expected", "withheld", "currency")
_TITLE = "Tax withheld from us"

DATASETS = (
    Dataset(
        code=_CODE,
        label=_TITLE,
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=True,
        reader=_Withheld(),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("date", type=ColumnType.DATE, label="Date"),
            SourceColumn("jurisdiction", label="Jurisdiction"),
            SourceColumn("document", label="Document"),
            SourceColumn("expected", type=ColumnType.MONEY, label="Expected"),
            SourceColumn("withheld", type=ColumnType.MONEY, label="Withheld"),
            SourceColumn("currency", label="Currency"),
        ),
        currencies={"expected": "currency", "withheld": "currency"},
    ),
    Dataset(
        code="tax.asset_years",
        label="Assets for tax by year",
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=True,
        reader=_AssetYears(),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("date", type=ColumnType.DATE, label="Year ends or disposed"),
            SourceColumn("kind", label="Book kind"),
            SourceColumn("asset", label="Asset"),
            SourceColumn("what", label="What"),
            SourceColumn("written_off", type=ColumnType.MONEY, label="Written off"),
            SourceColumn("value", type=ColumnType.MONEY, label="Value left"),
            SourceColumn("gain_or_loss", type=ColumnType.MONEY, label="Gain or loss"),
            SourceColumn("currency", label="Currency"),
        ),
        currencies={
            "written_off": "currency",
            "value": "currency",
            "gain_or_loss": "currency",
        },
    ),
    Dataset(
        code="tax.filed",
        label="Tax as filed",
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=True,
        reader=Filed(),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("date", type=ColumnType.DATE, label="Date"),
            SourceColumn("tax", label="Tax"),
            SourceColumn("kind", label="Kind"),
            SourceColumn("side", label="Side"),
            SourceColumn("document", label="Document"),
            SourceColumn("counterparty", label="Other party"),
            SourceColumn("base", type=ColumnType.MONEY, label="On"),
            SourceColumn("amount", type=ColumnType.MONEY, label="Tax amount"),
            SourceColumn("currency", label="Currency"),
            SourceColumn("period", label="Return period"),
            SourceColumn("filed_as", label="Filing reference"),
            SourceColumn("brought_forward", label="Brought forward"),
            SourceColumn(
                "held", type=ColumnType.MONEY, label="Held today, not in a return yet"
            ),
        ),
        currencies={"base": "currency", "amount": "currency", "held": "currency"},
    ),
    Dataset(
        code="tax.liability",
        label="Tax owed by period",
        permission=READ,
        export_permission=EXPORT,
        key="id",
        order=("id",),
        dated=True,
        reader=Liability(),
        columns=(
            SourceColumn("id", label="Id"),
            SourceColumn("return", label="Return"),
            SourceColumn("from", type=ColumnType.DATE, label="From"),
            SourceColumn("to", type=ColumnType.DATE, label="To"),
            SourceColumn("due", type=ColumnType.DATE, label="Due"),
            SourceColumn("state", label="State"),
            SourceColumn("payment", label="Payment"),
            SourceColumn("paid", type=ColumnType.MONEY, label="Paid"),
            SourceColumn("difference", type=ColumnType.MONEY, label="Difference"),
            SourceColumn("amount", type=ColumnType.MONEY, label="To pay"),
            SourceColumn("currency", label="Currency"),
            SourceColumn("late_days", type=ColumnType.INTEGER, label="Days late"),
        ),
        currencies={"amount": "currency"},
    ),
)

PAGE = Report(
    code="tax_reports.withheld_from_us",
    title=LocalizedText(f"{_CODE}.title", _TITLE),
    address="/tax/withheld-from-us",
    read=READ,
    data=_CODE,
    columns=_SHOWN,
    totals=("withheld",),
)

FILED_PAGE = Report(
    code="tax_reports.filed",
    title=LocalizedText("tax.filed.title", "Tax as filed"),
    address="/tax/filed",
    read=READ,
    data="tax.filed",
    columns=(
        "date",
        "tax",
        "side",
        "document",
        "base",
        "amount",
        "currency",
        "period",
        "filed_as",
        "brought_forward",
        "held",
    ),
    totals=("base", "amount", "held"),
)
LIABILITY_PAGE = Report(
    code="tax_reports.liability",
    title=LocalizedText("tax.liability.title", "Tax owed by period"),
    address="/tax/owed",
    read=READ,
    data="tax.liability",
    columns=(
        "return",
        "from",
        "to",
        "due",
        "state",
        "amount",
        "payment",
        "difference",
        "currency",
        "late_days",
    ),
    totals=("amount",),
)
ASSET_YEARS_PAGE = Report(
    code="tax_reports.asset_years",
    title=LocalizedText("tax.asset_years.title", "Assets for tax by year"),
    address="/tax/asset-years",
    read=READ,
    data="tax.asset_years",
    columns=(
        "date",
        "kind",
        "asset",
        "what",
        "written_off",
        "value",
        "gain_or_loss",
        "currency",
    ),
    totals=("written_off", "gain_or_loss"),
)
_PAGES = (LIABILITY_PAGE, FILED_PAGE, PAGE, ASSET_YEARS_PAGE)

router = APIRouter(tags=["web"])
for _page in _PAGES:
    page_slot(router, _page)

SURFACE = WebSurfaceContribution(
    code="tax_reports",
    facet="staff_admin",
    routers=(router,),
    pages=tuple(page.web_page for page in _PAGES),
    navigation=tuple(
        nav_item(page, order=300 + number) for number, page in enumerate(_PAGES)
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = [
    "ASSET_YEARS_POINT",
    "DATASETS",
    "EXPORT",
    "PAGE",
    "READ",
    "SURFACE",
]
