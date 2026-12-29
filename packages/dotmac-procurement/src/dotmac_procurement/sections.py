"""The quotes of a request side by side, on the request's page."""

from __future__ import annotations

import json
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ListContext, Viewer
from dotmac_kernel.models import Party
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import ColumnElement, exists, or_, select
from sqlalchemy.orm import aliased

from dotmac_procurement.contracts import (
    STAFF_SOURCE,
    BidStatus,
    PurchaseOrderStatus,
    SourcingStatus,
)
from dotmac_procurement.models import (
    BidEvaluation,
    BidLine,
    BidSubmission,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseRequisition,
    SourcingEvent,
    SourcingInvitation,
)
from dotmac_procurement.vendor_people import requests_of, vendors_of


def unsealed(viewer: Viewer) -> ColumnElement[bool]:
    """A quote somebody is typing in is theirs; the others while their request
    does not keep them closed any more."""
    return or_(
        (BidSubmission.status == BidStatus.DRAFT)
        & (BidSubmission.typed_by == viewer.person_id),
        ~exists(
            select(SourcingEvent.id).where(
                SourcingEvent.tenant_id == BidSubmission.tenant_id,
                SourcingEvent.id == BidSubmission.event_id,
                SourcingEvent.status == SourcingStatus.PUBLISHED,
                SourcingEvent.amounts_sealed,
            )
        ),
    )


# Whoever has a stake in a request sees nothing of it as staff, whatever their
# rights: not what is expected, not what others quote.


def request_barred(viewer: Viewer) -> ColumnElement[bool]:
    return SourcingEvent.id.not_in(requests_of(viewer.person_id))


def invitation_barred(viewer: Viewer) -> ColumnElement[bool]:
    return SourcingInvitation.event_id.not_in(requests_of(viewer.person_id))


def quote_barred(viewer: Viewer) -> ColumnElement[bool]:
    """Nor does anybody of the staff see what a vendor has not sent."""
    return BidSubmission.event_id.not_in(requests_of(viewer.person_id)) & ~(
        (BidSubmission.status == BidStatus.DRAFT)
        & (BidSubmission.source_owner != STAFF_SOURCE)
    )


def _order_open_to(order: Any, person: UUID) -> ColumnElement[bool]:
    """While an order from a quote request is open, whoever had a stake in the
    request for another vendor does not read what the winner asked."""
    chosen = select(BidEvaluation.id).where(
        BidEvaluation.event_id.in_(requests_of(person))
    )
    kept: ColumnElement[bool] = ~(
        order.status.not_in((PurchaseOrderStatus.CLOSED, PurchaseOrderStatus.CANCELLED))
        & order.source_evaluation_id.is_not(None)
        & order.source_evaluation_id.in_(chosen)
        & (order.supplier_party_id != person)
        & order.supplier_party_id.not_in(vendors_of(person))
    )
    return kept


def order_barred(viewer: Viewer) -> ColumnElement[bool]:
    return _order_open_to(PurchaseOrder, UUID(str(viewer.person_id)))


def change_barred(viewer: Viewer) -> ColumnElement[bool]:
    order = aliased(PurchaseOrder)
    return PurchaseOrderChange.purchase_order.in_(
        select(order.id).where(_order_open_to(order, viewer.person_id))
    )


def _lost(ctx: ListContext, order_id: UUID | None) -> LocalizedText | None:
    if order_id is None:
        return None
    mine = (PurchaseOrder.tenant_id == ctx.tenant_id) & (PurchaseOrder.id == order_id)
    if ctx.db.scalar(select(PurchaseOrder.id).where(mine)) is None:
        return None
    shown = _order_open_to(PurchaseOrder, UUID(ctx.actor_id))
    return None if ctx.db.scalar(select(PurchaseOrder.id).where(mine, shown)) else STAKE


def order_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    return _lost(ctx, record_id)


def change_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    row = ctx.db.get(PurchaseOrderChange, record_id)
    return None if row is None else _lost(ctx, row.purchase_order)


def requisition_barred(viewer: Viewer) -> ColumnElement[bool]:
    """The purchase request behind such a request says what is expected."""
    event = aliased(SourcingEvent)
    return PurchaseRequisition.id.not_in(
        select(event.source_requisition_id).where(
            event.source_requisition_id.is_not(None),
            event.id.in_(requests_of(viewer.person_id)),
        )
    )


#: Said on the page in place of a record a person's own stake keeps from them.
STAKE: Final = LocalizedText(
    "procurement.stake",
    "You belong to a vendor asked for this work, so another person handles it.",
)


def _stake(ctx: ListContext, request_id: UUID | None) -> LocalizedText | None:
    """The sentence, where this person has a stake in that quote request of
    this organisation; nothing of the request."""
    if request_id is None:
        return None
    mine = requests_of(UUID(ctx.actor_id))
    found = ctx.db.scalar(
        mine.where(
            mine.selected_columns[0] == request_id,
            mine.selected_columns[0].table.c.tenant_id == ctx.tenant_id,
        ).limit(1)
    )
    return None if found is None else STAKE


def request_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    return _stake(ctx, record_id)


def invitation_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    row = ctx.db.get(SourcingInvitation, record_id)
    return None if row is None else _stake(ctx, row.event_id)


def quote_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    row = ctx.db.get(BidSubmission, record_id)
    return None if row is None else _stake(ctx, row.event_id)


def requisition_why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
    events = ctx.db.scalars(
        select(SourcingEvent.id).where(
            SourcingEvent.tenant_id == ctx.tenant_id,
            SourcingEvent.source_requisition_id == record_id,
        )
    )
    return next((said for x in events if (said := _stake(ctx, x))), None)


def _hidden(ctx: ListContext, request: SourcingEvent | None) -> bool:
    """A request whose quotes this person may not read here."""
    if request is None or request.tenant_id != ctx.tenant_id:
        return True
    if request.status == SourcingStatus.PUBLISHED and request.amounts_sealed:
        return True
    mine = requests_of(UUID(ctx.actor_id))
    return ctx.db.scalar(mine.where(mine.selected_columns[0] == request.id)) is not None


def _quotes(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Every quote sent in, cheapest first, with its price for each line."""
    if not ctx.can("procurement.vendor_quote.read"):
        return []
    db = ctx.db
    request = db.get(SourcingEvent, UUID(record_id))
    if request is None or _hidden(ctx, request):
        return []
    bids = db.scalars(
        select(BidSubmission)
        .where(
            BidSubmission.tenant_id == ctx.tenant_id,
            BidSubmission.event_id == UUID(record_id),
            BidSubmission.status.not_in((BidStatus.DRAFT, BidStatus.WITHDRAWN)),
        )
        .order_by(BidSubmission.total_amount, BidSubmission.response_number)
        .limit(limit)
        .offset(offset)
    ).all()
    out = []
    for bid in bids:
        vendor = db.get(Party, bid.supplier_party_id) if bid.supplier_party_id else None
        lines = db.scalars(
            select(BidLine)
            .where(BidLine.tenant_id == ctx.tenant_id, BidLine.bid_id == bid.id)
            .order_by(BidLine.line_number)
        )
        priced = "; ".join(f"{x.line_number}: {x.unit_price:,.2f}" for x in lines)
        days = bid.delivery_period_days
        out.append(
            Entry(
                str(bid.id),
                bid.received_at,
                vendor.display_name if vendor else bid.response_number,
                f"{bid.currency_code} {bid.total_amount:,.2f}"
                + (f", {days} days" if days is not None else "")
                + f" | {priced}",
                badge=bid.status.value,
            )
        )
    return out


COMPARISON = EntriesSection(
    "comparison",
    LocalizedText("procurement.section.comparison", "Quotes compared"),
    _quotes,
    read="procurement.quote_request.read",
)


def _sent(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    """Every quote as it was sent in, earlier ones too."""
    if not ctx.can("procurement.vendor_quote.read"):
        return []
    db = ctx.db
    request = db.get(SourcingEvent, UUID(record_id))
    if request is None or _hidden(ctx, request):
        return []
    rows = db.scalars(
        select(ProcurementEvidence)
        .where(
            ProcurementEvidence.tenant_id == ctx.tenant_id,
            ProcurementEvidence.aggregate_id == request.id,
            ProcurementEvidence.event_type == "procurement.quote_sent.v1",
        )
        .order_by(ProcurementEvidence.sequence)
        .limit(limit)
        .offset(offset)
    )
    out = []
    for row in rows:
        said = json.loads(row.details_json)
        vendor = db.get(Party, UUID(said["vendor_id"]))
        priced = "; ".join(f"{n}: {price}" for n, price in said["lines"])
        out.append(
            Entry(
                str(row.id),
                row.occurred_at,
                vendor.display_name if vendor else said["quote_id"],
                f"{said['currency']} {said['total']} | {priced}",
            )
        )
    return out


SENT = EntriesSection(
    "quotes_sent",
    LocalizedText("procurement.section.quotes_sent", "Quotes as sent in"),
    _sent,
    read="procurement.quote_request.read",
)
