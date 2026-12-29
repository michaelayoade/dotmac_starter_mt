"""What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from dotmac_customers import Account, Moment, Source, money
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.models import Quote, SalesOrder


def _quotes(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    rows = db.execute(
        select(
            Quote.id,
            Quote.created_at,
            Quote.number,
            Quote.currency,
            Quote.total,
            Quote.status,
        )
        .where(Quote.tenant_id == a.tenant_id, Quote.customer_id == a.id)
        .order_by(Quote.created_at.desc(), Quote.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(key),
            when,
            f"{number or 'No number'}, {money(currency, total)}",
            str(status).replace("_", " "),
        )
        for key, when, number, currency, total, status in rows
    )


def _orders(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    rows = db.execute(
        select(
            SalesOrder.id,
            SalesOrder.created_at,
            SalesOrder.number,
            SalesOrder.currency,
            SalesOrder.total,
            SalesOrder.status,
        )
        .where(SalesOrder.tenant_id == a.tenant_id, SalesOrder.customer_ref == a.id)
        .order_by(SalesOrder.created_at.desc(), SalesOrder.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(
            str(key),
            when,
            f"{number}, {money(currency, total)}",
            str(status).replace("_", " "),
        )
        for key, when, number, currency, total, status in rows
    )


QUOTES: Final = Source("sales.quotes", "quote", "Quote", _quotes)
ORDERS: Final = Source("sales.orders", "order", "Order", _orders)

__all__ = ["ORDERS", "QUOTES"]
