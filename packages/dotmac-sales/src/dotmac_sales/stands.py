"""The orders side's answer to what still stands of an accepted sale, for the
figures of won leads. A won lead stays won: figures show beside it how many were
cancelled before the service began, and money counts only what wasn't cancelled.

A line nobody had started on goes with its order's cancelling; what is running
keeps its line open. So an order was cancelled before the service began when it
is cancelled and no line of it is left.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_sales.models import (
    Lead,
    LineStatus,
    OrderStatus,
    SalesOrder,
    SalesOrderLine,
)

__all__ = ["Stands", "note_cancelled", "order_stands"]

_line: Any = SalesOrderLine


def note_cancelled(db: Session, order: Any) -> None:
    """Sets ``cancelled_before_service`` on the order and on its lead from what
    is so now, and takes it back the same way. Called by every road that makes
    or cancels an order or a line, and by any that would undo a cancelling.

    A lead has it while every one of its orders has it."""
    order.cancelled_before_service = order.status == OrderStatus.CANCELLED and all(
        line.status == LineStatus.CANCELLED for line in order.lines
    )
    if order.lead_id is None:
        return
    lead = db.get(Lead, order.lead_id, with_for_update=True)
    others = db.scalars(
        sa.select(SalesOrder.cancelled_before_service).where(
            SalesOrder.tenant_id == order.tenant_id,
            SalesOrder.lead_id == order.lead_id,
            SalesOrder.id != order.id,
        )
    )
    lead.cancelled_before_service = order.cancelled_before_service and all(others)


class Stands(NamedTuple):
    #: Cancelled before any of its service began.
    before_service: Any
    #: The accepted total less the cancelled lines, in the order's currency.
    money: Any


def order_stands(order: Any = SalesOrder) -> Stands:
    """Expressions over ``order``'s row, for a question that selects from it."""
    gone = (
        sa.select(sa.func.coalesce(sa.func.sum(_line.amount), 0))
        .where(
            _line.tenant_id == order.tenant_id,
            _line.order_id == order.id,
            _line.status == LineStatus.CANCELLED.value,
        )
        .scalar_subquery()
    )
    return Stands(order.cancelled_before_service, order.total - gone)
