"""How sales is measured (starter-measures.md): each figure with the records
behind it, from facts kept as they happen. No combined score.

A line's person is who did it then: the one first in touch, who took the lead
up, who sent the quote, whose it was when it was won. What happened by itself
has no person. What was not kept is not measured; it is never zero. Money is
never added across currencies.
"""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import equals, field, join, protect, query_dataset
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.measures import Measure

from dotmac_sales.contracts import LeadStatus
from dotmac_sales.intake import LeadEnquiry
from dotmac_sales.models import (
    Lead,
    LeadMoment,
    LineStatus,
    Quote,
    SalesOrder,
    SalesOrderLine,
)
from dotmac_sales.moments import CONTACTED, GIVEN, TAKEN

__all__ = ["DATASETS", "MEASURES", "SEES_ALL"]

#: Other people's figures; everyone sees their own.
SEES_ALL: Final = "sales.staff_figures"
_SHOWN: Final = Use.LIST
_WHOSE: Final = Use.LIST | Use.FILTER

_moment: Any = LeadMoment
_lead: Any = Lead
_quote: Any = Quote
_order: Any = SalesOrder


def _field(code: str, name: str, expression: Any, label: str, **more: Any) -> Any:
    more.setdefault("uses", _SHOWN)
    return field(name, expression, label, label_id=f"{code}.{name}", **more)


#: Won, and every order of it cancelled before its service began.
_WON_CANCELLED: Any = sa.and_(
    _lead.status == LeadStatus.WON.value, _lead.cancelled_before_service.is_(True)
)


def _staff(person: Any) -> dict[str, Any]:
    return {"sees_all": SEES_ALL, "own": lambda viewer: person == viewer.person_id}


def _word(value: str) -> Any:
    return sa.literal(value, sa.String())


# ── what was done on a lead ──
_STEPS: Final = "sales.lead_step"
#: Who did it: the new holder where there is one, else whoever acted.
_DID: Any = sa.func.coalesce(_moment.person_id, _moment.by_id)
_STEP: Any = sa.case(
    (
        sa.and_(_moment.is_first.is_(True), _moment.moment.in_((TAKEN, GIVEN))),
        _word("taken_up"),
    ),
    (
        sa.and_(_moment.is_first.is_(True), _moment.moment == CONTACTED),
        _word("first_contact"),
    ),
    else_=_moment.moment,
)
LEAD_STEPS: Final[Dataset] = query_dataset(
    code=_STEPS,
    label="Steps on leads",
    permission="sales.lead.read",
    model=_moment,
    organisation=_moment.tenant_id,
    key="id",
    period=_moment.at,
    fields=(
        _field(_STEPS, "id", _moment.id, "Id"),
        _field(_STEPS, "at", _moment.at, "When", type=ColumnType.DATETIME),
        _field(_STEPS, "record_kind", _word("lead"), "Kind of record"),
        _field(_STEPS, "record", _moment.lead_id, "Lead"),
        _field(_STEPS, "person_id", _DID, "Who", uses=_WHOSE),
        _field(_STEPS, "step", _STEP, "Step", uses=_WHOSE),
        _field(
            _STEPS,
            "hours",
            # empty but on the first contact of a lead somebody asked about
            sa.extract("epoch", _moment.at - _moment.since_at) / 3600,
            "Hours since the enquiry",
            type=ColumnType.DECIMAL,
        ),
    ),
    filters=(equals("person_id"), equals("step")),
    # what the worked-out fields read
    protections=tuple(
        protect(column, private=False)
        for column in (
            _moment.person_id,
            _moment.by_id,
            _moment.moment,
            _moment.is_first,
            _moment.since_at,
        )
    ),
    **_staff(_DID),
)

# ── leads, and whether they became customers ──
_OUTCOMES: Final = "sales.lead_outcome"
LEAD_OUTCOMES: Final[Dataset] = query_dataset(
    code=_OUTCOMES,
    label="Leads and what became of them",
    permission="sales.lead.read",
    model=_lead,
    organisation=_lead.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_lead.created_at,
    fields=(
        _field(_OUTCOMES, "id", _lead.id, "Id"),
        _field(
            _OUTCOMES, "at", _lead.created_at, "Lead made", type=ColumnType.DATETIME
        ),
        _field(_OUTCOMES, "record_kind", _word("lead"), "Kind of record"),
        _field(_OUTCOMES, "record", _lead.id, "Lead"),
        _field(
            _OUTCOMES,
            "won",
            _lead.status == LeadStatus.WON.value,
            "Became a customer",
            type=ColumnType.BOOLEAN,
        ),
        _field(
            _OUTCOMES,
            "cancelled",
            _WON_CANCELLED,
            "Cancelled before service began",
            type=ColumnType.BOOLEAN,
        ),
    ),
    protections=(
        protect(_lead.status, private=False),
        protect(_lead.cancelled_before_service, private=False),
    ),
)

# ── quotes sent ──
_QUOTES: Final = "sales.quote_sent"
QUOTES_SENT: Final[Dataset] = query_dataset(
    code=_QUOTES,
    label="Quotes sent",
    permission="sales.quote.read",
    model=_quote,
    organisation=_quote.tenant_id,
    key="id",
    period=_quote.sent_at,
    fields=(
        _field(_QUOTES, "id", _quote.id, "Id"),
        _field(_QUOTES, "at", _quote.sent_at, "Sent", type=ColumnType.DATETIME),
        _field(_QUOTES, "record_kind", _word("quote"), "Kind of record"),
        _field(_QUOTES, "record", _quote.id, "Quote"),
        _field(_QUOTES, "person_id", _quote.sent_by_id, "Who", uses=_WHOSE),
    ),
    filters=(equals("person_id"),),
    **_staff(_quote.sent_by_id),
)

# ── what was won ──
_SALES: Final = "sales.sale"
_STANDS: Any = sa.case(
    (_order.cancelled_before_service.is_(True), _word("cancelled_before_service")),
    else_=_word("yes"),
)
SALES: Final[Dataset] = query_dataset(
    code=_SALES,
    label="Sales won",
    permission="sales.order.read",
    model=_order,
    organisation=_order.tenant_id,
    key="id",
    period=_order.created_at,
    fields=(
        _field(_SALES, "id", _order.id, "Id"),
        _field(_SALES, "at", _order.created_at, "Won", type=ColumnType.DATETIME),
        _field(_SALES, "record_kind", _word("order"), "Kind of record"),
        _field(_SALES, "record", _order.id, "Order"),
        _field(_SALES, "person_id", _order.sold_by_id, "Who", uses=_WHOSE),
        _field(_SALES, "standing", _STANDS, "Stands", uses=_WHOSE),
        _field(_SALES, "total", _order.total, "Accepted total", type=ColumnType.MONEY),
        _field(_SALES, "currency", _order.currency, "Currency"),
    ),
    filters=(equals("person_id"), equals("standing")),
    currencies={"total": "currency"},
    protections=(protect(_order.cancelled_before_service, private=False),),
    **_staff(_order.sold_by_id),
)

# ── enquiries, per campaign and per form ──
# Marketing's figure, nobody's own: not a measure of staff.
_ENQUIRIES: Final = "sales.measured_enquiries"
_enquiry: Any = LeadEnquiry
#: The campaign an enquiry is counted under: the link code in small letters, so
#: that capitals make no other campaign; without one, the campaign its advert
#: belongs to, else the platform's own campaign. What is kept stays as it came.
_CAMPAIGN: Any = sa.case(
    (
        _enquiry.campaign_code.is_not(None),
        sa.func.lower(_enquiry.campaign_code),
    ),
    (
        _enquiry.campaign_id.is_not(None),
        sa.func.concat(_word("campaign "), sa.cast(_enquiry.campaign_id, sa.String)),
    ),
    (
        _enquiry.platform_campaign_ref.is_not(None),
        sa.func.concat(_word("platform campaign "), _enquiry.platform_campaign_ref),
    ),
    else_=_word("no code"),
)
#: A platform's form by its name; ours is its own source.
_FORM: Any = sa.case(
    (_enquiry.form_name.is_not(None), _enquiry.form_name),
    (_enquiry.method == "form", _enquiry.source_kind),
    else_=_word("no form"),
)
ENQUIRIES: Final[Dataset] = query_dataset(
    code=_ENQUIRIES,
    label="Enquiries measured",
    permission="sales.lead_enquiry.read",
    model=_enquiry,
    organisation=_enquiry.tenant_id,
    key="id",
    every_reader_sees_all=True,
    period=_enquiry.received_at,
    fields=(
        _field(_ENQUIRIES, "id", _enquiry.id, "Id"),
        _field(
            _ENQUIRIES,
            "at",
            _enquiry.received_at,
            "Received",
            type=ColumnType.DATETIME,
        ),
        _field(_ENQUIRIES, "record_kind", _word("lead_enquiry"), "Kind of record"),
        _field(_ENQUIRIES, "record", sa.cast(_enquiry.id, sa.String), "Enquiry"),
        _field(_ENQUIRIES, "campaign", _CAMPAIGN, "Campaign"),
        _field(_ENQUIRIES, "form", _FORM, "Form"),
    ),
    protections=tuple(
        protect(column, private=False)
        for column in (
            _enquiry.campaign_code,
            _enquiry.campaign_id,
            _enquiry.platform_campaign_ref,
            _enquiry.form_name,
            _enquiry.method,
            _enquiry.source_kind,
        )
    ),
)

# the money of what was won, line by line: a cancelled line's money is gone, and
# what is running keeps its line, also on a cancelled order
_SALE_LINES: Final = "sales.sale_line"
#: The report's: a seller reads their own with the lead right, all with the
#: order right.
_WON_LINES: Final = "sales.won_line"
_line: Any = SalesOrderLine
_LINE_STANDS: Any = sa.case(
    (_line.status != LineStatus.CANCELLED.value, _word("yes")), else_=_word("no")
)


def _sale_lines(code: str, label: str, right: str, **who: Any) -> Dataset:
    return query_dataset(
        code=code,
        label=label,
        permission=right,
        model=_line,
        organisation=_line.tenant_id,
        key="id",
        joins=(
            join(
                _order,
                sa.and_(
                    _order.tenant_id == _line.tenant_id,
                    _order.id == _line.order_id,
                ),
            ),
        ),
        period=_order.created_at,
        fields=(
            _field(code, "id", _line.id, "Id"),
            _field(code, "at", _order.created_at, "Won", type=ColumnType.DATETIME),
            _field(code, "record_kind", _word("order"), "Kind of record"),
            _field(code, "record", _order.id, "Order"),
            _field(code, "person_id", _order.sold_by_id, "Who", uses=_WHOSE),
            _field(code, "standing", _LINE_STANDS, "Stands", uses=_WHOSE),
            _field(code, "money", _line.amount, "Value", type=ColumnType.MONEY),
            _field(code, "currency", _order.currency, "Currency"),
        ),
        filters=(equals("person_id"), equals("standing")),
        currencies={"money": "currency"},
        protections=(protect(_line.status, private=False),),
        **who,
    )


SALE_LINES: Final = _sale_lines(
    _SALE_LINES,
    "Lines of sales won",
    "sales.order.read",
    **_staff(_order.sold_by_id),
)
WON_LINES: Final = _sale_lines(
    _WON_LINES,
    "Value of sales won",
    "sales.lead.read",
    sees_all="sales.order.read",
    own=lambda viewer: _order.sold_by_id == viewer.person_id,
)

DATASETS: Final = (
    LEAD_STEPS,
    LEAD_OUTCOMES,
    QUOTES_SENT,
    SALES,
    SALE_LINES,
    WON_LINES,
    ENQUIRIES,
)

MEASURES: Final = (
    Measure(
        "sales.time_to_first_contact",
        "Time to first contact",
        "Middle value of the hours, nights and weekends included, from a lead's "
        "first enquiry to the first time a person was in touch, by when that was.",
        _STEPS,
        "median",
        "hours",
        False,
        value="hours",
        team="",
        where={"step": "first_contact"},
    ),
    Measure(
        "sales.leads_taken_up",
        "Leads taken up",
        "Leads a person took or was given, each counted once for that person.",
        _STEPS,
        "count",
        "count",
        True,
        team="",
        where={"step": "taken_up"},
    ),
    Measure(
        "sales.enquiry_to_customer",
        "From enquiry to customer",
        "Of the leads made in the period, the share won so far. Recent months "
        "still have open leads.",
        _OUTCOMES,
        "share",
        "share",
        True,
        value="won",
        person="",
        team="",
    ),
    Measure(
        "sales.won_then_cancelled",
        "Won, then cancelled before service began",
        "Of the leads made in the period, the share won whose every order was "
        "cancelled before its service began. Read beside the share won.",
        _OUTCOMES,
        "share",
        "share",
        False,
        value="cancelled",
        person="",
        team="",
    ),
    Measure(
        "sales.quotes_sent",
        "Quotes sent",
        "Quotes sent in the period, by who sent them; a quote sent again counts "
        "at its last sending.",
        _QUOTES,
        "count",
        "count",
        None,
        team="",
    ),
    Measure(
        "sales.won",
        "Won",
        "Accepted quotes, by whose the quote was when it was accepted, also "
        "those cancelled later. An order still waiting for its payment counts.",
        _SALES,
        "count",
        "count",
        True,
        team="",
    ),
    Measure(
        "sales.won_cancelled",
        "Won, cancelled before service began",
        "Of the accepted quotes, those whose order was cancelled before any of "
        "its service began.",
        _SALES,
        "count",
        "count",
        False,
        team="",
        where={"standing": "cancelled_before_service"},
    ),
    Measure(
        "sales.value_won",
        "Value won",
        "The accepted money of what wasn't cancelled, by order line, each "
        "currency by itself.",
        _SALE_LINES,
        "sum",
        "money",
        True,
        value="money",
        team="",
        currency="currency",
        split_by=("person_id",),
        where={"standing": "yes"},
    ),
    Measure(
        "sales.campaign_enquiries",
        "Enquiries by campaign and form",
        "Enquiries received in the days asked, split by campaign (the link code, "
        "capitals aside; else the campaign of the advert; else no code) or by "
        "the form they came in by.",
        _ENQUIRIES,
        "count",
        "count",
        True,
        person="",
        team="",
        split_by=("campaign", "form"),
    ),
)
