"""What became of a campaign's enquiries, read through their relationships:
enquiry, lead, quote, order. Nothing is copied onto them.

A lead counts for one campaign, that of its first contact (or its last, by the
campaigns' setting); a lead whose first contact named no campaign counts for
none. Every contact that named it is counted as an enquiry. Money is per
currency, and only for who may see orders. Invoiced and received are the
books' to say: the sales of each campaign are named for whoever keeps them,
each sale under one campaign only."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_zone
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_sales.models import (
    LeadEnquiry,
    LeadMoment,
    OrderStatus,
    Quote,
    SalesOrder,
    SalesOrderLine,
)
from dotmac_sales.moments import TAKEN
from dotmac_sales.stands import order_stands

__all__ = ["campaign_results", "counted_for"]

_MONEY: Final = "sales.order.read"


def counted_for(
    contacts: list[tuple[UUID, Any]], *, last: bool
) -> dict[UUID, UUID | None]:
    """``(lead, campaign or None)`` of every contact, oldest first: the one
    campaign each lead counts for."""
    out: dict[UUID, UUID | None] = {}
    for lead, campaign in contacts:
        if last or lead not in out:
            out[lead] = campaign
    return out


def campaign_results(
    db: Session,
    tenant_id: UUID,
    campaigns: Mapping[UUID, str],
    can: Callable[[str], bool],
    *,
    last: bool = False,
    ends: Mapping[UUID, date] | None = None,
) -> dict[UUID, dict[str, Any]]:
    by_code = {code: key for key, code in campaigns.items()}
    named = or_(
        LeadEnquiry.campaign_id.in_(list(campaigns)),
        func.lower(LeadEnquiry.campaign_code).in_(list(by_code)),
    )

    def campaign_of(found_id: UUID | None, code: str | None) -> UUID | None:
        if found_id in campaigns:
            return found_id
        return by_code.get((code or "").lower())

    out: dict[UUID, dict[str, Any]] = {
        key: dict.fromkeys(
            (
                "enquiries",
                "after_end",
                "leads",
                "leads_taken_up",
                "quotes",
                "orders",
                "orders_waiting",
                "orders_cancelled",
                "customers",
            ),
            0,
        )
        for key in campaigns
    }
    # every contact of the leads any of these campaigns reached
    reached = (
        select(LeadEnquiry.lead_id)
        .where(LeadEnquiry.tenant_id == tenant_id, named)
        .distinct()
    )
    contacts = []
    # the company's days, in its own time zone; read once for every contact
    zone = company_zone(db, tenant_id) if ends else None
    for lead, found_id, code, at in db.execute(
        select(
            LeadEnquiry.lead_id,
            LeadEnquiry.campaign_id,
            LeadEnquiry.campaign_code,
            LeadEnquiry.received_at,
        )
        .where(LeadEnquiry.tenant_id == tenant_id, LeadEnquiry.lead_id.in_(reached))
        .order_by(LeadEnquiry.received_at, LeadEnquiry.id)
    ):
        campaign = campaign_of(found_id, code)
        if campaign is not None:
            out[campaign]["enquiries"] += 1
            end = (ends or {}).get(campaign)
            if end is not None and at is not None:
                out[campaign]["after_end"] += at.astimezone(zone).date() > end
        contacts.append((lead, campaign))
    leads = {
        lead: campaign
        for lead, campaign in counted_for(contacts, last=last).items()
        if campaign is not None
    }
    for campaign in leads.values():
        out[campaign]["leads"] += 1
    for found in out.values():
        found["sales"] = []
    if not leads:
        return out
    for lead in db.scalars(
        select(LeadMoment.lead_id)
        .where(
            LeadMoment.tenant_id == tenant_id,
            LeadMoment.lead_id.in_(list(leads)),
            LeadMoment.moment == TAKEN,
        )
        .distinct()
    ):
        out[leads[lead]]["leads_taken_up"] += 1
    for lead in db.scalars(
        select(Quote.lead_id).where(
            Quote.tenant_id == tenant_id, Quote.lead_id.in_(list(leads))
        )
    ):
        out[leads[lead]]["quotes"] += 1
    customers: dict[UUID, set[UUID]] = {}
    won: dict[UUID, dict[str, Decimal]] = {}
    # an order that waits for its payment is no sale yet: said by itself
    for lead in db.scalars(
        select(SalesOrder.lead_id).where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.lead_id.in_(list(leads)),
            SalesOrder.status == OrderStatus.WAITING_PAYMENT,
            # one held again after money was taken back counts in neither
            SalesOrder.held_by.is_(None),
        )
    ):
        out[leads[lead]]["orders_waiting"] += 1
    stands = order_stands(SalesOrder)
    for lead, customer, currency, value, cancelled in db.execute(
        select(
            SalesOrder.lead_id,
            SalesOrder.customer_ref,
            SalesOrder.currency,
            stands.money,
            stands.before_service,
        ).where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.lead_id.in_(list(leads)),
            SalesOrder.status.in_((OrderStatus.CONFIRMED, OrderStatus.CANCELLED)),
        )
    ):
        campaign = leads[lead]
        out[campaign]["orders"] += 1
        out[campaign]["orders_cancelled"] += bool(cancelled)
        if customer is not None:
            customers.setdefault(campaign, set()).add(customer)
        if value:
            held = won.setdefault(campaign, {})
            held[currency] = held.get(currency, Decimal(0)) + value
    for campaign, found in customers.items():
        out[campaign]["customers"] = len(found)
    # every order, cancelled ones too: money kept on one was still received
    lines: dict[UUID, list[str]] = {}
    for order_id, line_id in db.execute(
        select(SalesOrderLine.order_id, SalesOrderLine.id)
        .join(SalesOrder, SalesOrder.id == SalesOrderLine.order_id)
        .where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrderLine.tenant_id == tenant_id,
            SalesOrder.lead_id.in_(list(leads)),
        )
    ):
        lines.setdefault(order_id, []).append(str(line_id))
    for order_id, lead in db.execute(
        select(SalesOrder.id, SalesOrder.lead_id).where(
            SalesOrder.tenant_id == tenant_id, SalesOrder.lead_id.in_(list(leads))
        )
    ):
        out[leads[lead]]["sales"].append(
            ("sales", str(order_id), tuple(lines.get(order_id, ())))
        )
    if can(_MONEY):
        for campaign, amounts in won.items():
            out[campaign]["won_value"] = amounts
    return out
