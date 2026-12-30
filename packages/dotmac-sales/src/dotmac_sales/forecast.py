"""What open leads are expected to bring, by the month they are expected to
close.

An expectation, never money won or invoiced: the lead's quote that was sent, or
else its expected value, weighted by the lead's chance. A lead takes its stage's
chance when it enters the stage (``definitions``).
Every figure stands beside the leads it is worked out from. Without a value or a
chance a lead is counted and adds nothing. Amounts are never added across
currencies, and a quote for a customer without a lead has no stage, so it is not
here.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    QueryJoin,
    asc,
    company_zone_name,
    equals,
    field,
    protect,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ColumnType, Dataset, DatasetQuery, Viewer
from dotmac_kernel.list_of import list_of
from dotmac_kernel.lists import FilterSpec, ListContext, figure, list_slot
from dotmac_kernel.models import Party
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter

from dotmac_sales.models import Lead, LeadStatus, Quote, QuoteStatus

CODE: Final = "sales.expectation"
READ: Final = "sales.lead.read"
_PAGE: Final = 500

_lead: Any = Lead
_quote: Any = Quote

#: The quote's total while it is out; else what the lead is thought to be worth.
_VALUE: Any = sa.func.coalesce(_quote.total, _lead.estimated_value)
_CURRENCY: Any = sa.func.coalesce(_quote.currency, _lead.currency)
_EXPECTED: Any = sa.func.round(_VALUE * _lead.probability / 100, 2)
#: The month the company reads the stored moment in.
_MONTH: Any = sa.cast(
    sa.func.date_trunc(
        "month", sa.func.timezone(company_zone_name(), _lead.expected_close_at)
    ),
    sa.Date(),
)


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"{CODE}.{key}", default)


def _field(name: str, expression: Any, label: str, type: Any = None) -> Any:
    return field(name, expression, label, type, label_id=f"{CODE}.{name}")


EXPECTATION: Final[Dataset] = query_dataset(
    code=CODE,
    label="Expected from open leads",
    permission=READ,
    model=_lead,
    organisation=_lead.tenant_id,
    key="id",
    every_reader_sees_all=True,
    # won and lost leads are not expected, whatever a person holds
    barred=lambda viewer: _lead.status.not_in(
        (LeadStatus.WON.value, LeadStatus.LOST.value)
    ),
    period=_lead.expected_close_at,
    joins=(
        QueryJoin(
            _quote,
            sa.and_(
                _quote.tenant_id == _lead.tenant_id,
                _quote.id == _lead.open_quote_id,
                _quote.status == QuoteStatus.SENT.value,
            ),
        ),
    ),
    fields=(
        _field("id", _lead.id, "Id"),
        _field("month", _MONTH, "Expected month", ColumnType.DATE),
        _field("title", _lead.title, "Lead"),
        _field("who", _lead.subject_label, "For whom"),
        _field("status", _lead.status, "Status"),
        _field("chance", _lead.probability, "Chance in percent", ColumnType.INTEGER),
        _field("value", _VALUE, "Value", ColumnType.MONEY),
        _field("expected", _EXPECTED, "Expectation", ColumnType.MONEY),
        _field("currency", _CURRENCY, "Currency"),
        _field("owner_id", _lead.owner_id, "Owner"),
    ),
    filters=(
        search("q", "title", "who"),
        equals("status"),
        equals("month"),
        equals("owner_id"),
    ),
    order=(asc("month"), asc("id")),
    currencies={"value": "currency", "expected": "currency"},
    protections=tuple(
        protect(column, private=False)
        for column in (
            _lead.expected_close_at,
            _lead.probability,
            _lead.estimated_value,
            _lead.currency,
            _lead.owner_id,
            _quote.total,
            _quote.currency,
        )
    ),
    title=("title",),
)


def _owners(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The owners of the leads this reader's forecast shows, and no others: read
    through the list's own data, so what narrows its rows narrows these."""
    if not ctx.can(READ):
        return ()
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    keys = EXPECTATION.reader.filtered_query(
        TenantScope(ctx.tenant_id), DatasetQuery(viewer, ("id",), {}, None, _PAGE)
    )
    owners = sa.select(_lead.owner_id).where(
        _lead.tenant_id == ctx.tenant_id, _lead.id.in_(keys)
    )
    found = ctx.db.execute(
        sa.select(Party.id, Party.display_name)
        .where(Party.tenant_id == ctx.tenant_id, Party.id.in_(owners))
        .order_by(Party.display_name)
    )
    return tuple((str(key), name) for key, name in found)


EXPECTATION_LIST: Final = list_of(
    EXPECTATION,
    title=_word("list", "Expected from open leads"),
    route="sales_expectation",
    columns=(
        "title",
        "who",
        "month",
        "status",
        "chance",
        "value",
        "expected",
        "currency",
        "owner_id",
    ),
    optional=("currency", "owner_id"),
    link="/sales/leads/{id}",
    # open leads only: a few thousand at most
    unindexed_rows=20000,
    # one person's share of the same figures; people are not ranked
    filters=(
        FilterSpec("month", _word("month", "Expected month"), kind="date"),
        FilterSpec("owner_id", _word("owner", "Owner"), options=_owners),
    ),
    cards=(
        figure(label=_word("leads", "Open leads")),
        figure(label=_word("expected", "Expectation"), total="expected"),
    ),
)

EXPECTATION_REPORT: Final = ReportDefinition(
    "sales.expectation_by_month",
    "Expected from open leads, by month",
    ReportShape(CODE, group_by=("month", "currency"), totals=(Total("expected"),)),
)

router = APIRouter(tags=["web"])
list_slot(
    router,
    CODE,
    name=EXPECTATION_LIST.spec.route,
    path="/sales/expectation",
    permission=READ,
)

SURFACE: Final = WebSurfaceContribution(
    code="sales_expectation",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code=CODE,
            region="primary",
            label=None,
            route_name=EXPECTATION_LIST.spec.route,
            order=199,
            required_any_permissions=(READ,),
        ),
    ),
    pages=(
        WebPage(EXPECTATION_LIST.spec.route, _word("list", "Expected from open leads")),
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["CODE", "EXPECTATION", "EXPECTATION_LIST", "EXPECTATION_REPORT", "SURFACE"]
