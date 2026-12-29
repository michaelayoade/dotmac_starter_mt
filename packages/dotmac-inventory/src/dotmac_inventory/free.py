"""What is free to promise or send out. The one place that says it.

On hand, less what is held for somebody, less what lies in a quarantined lot
and is not already held, less the pieces held one by one.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import (
    RETURNED_ISSUE,
    DocumentKind,
    DocumentStatus,
    LotStatus,
    SerialStatus,
)
from dotmac_inventory.models import (
    Lot,
    LotBalance,
    Serial,
    StockBalance,
    StockDocument,
    StockDocumentLine,
)


def used_elsewhere(db: Session, tenant_id: UUID, line: UUID, item: UUID) -> Decimal:
    """What was handed out for a sold line from stock that was not held for it,
    a technician's own on a visit, and has not come back."""
    issued = dict(
        db.execute(
            select(StockDocumentLine.id, StockDocumentLine.quantity)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.sold_line == line,
                StockDocumentLine.item == item,
                StockDocument.movement == DocumentKind.ISSUE,
                StockDocument.status == DocumentStatus.BOOKED,
            )
        ).all()
    )
    if not issued:
        return Decimal(0)
    back = db.scalar(
        select(func.sum(StockDocumentLine.quantity))
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_([str(x) for x in issued]),
            StockDocument.movement == DocumentKind.RECEIPT,
            StockDocument.caused_by_kind == RETURNED_ISSUE,
            StockDocument.status == DocumentStatus.BOOKED,
        )
    )
    return sum(issued.values(), Decimal(0)) - Decimal(back or 0)


def held_back(
    db: Session, tenant_id: UUID, item: UUID, warehouse: UUID | None
) -> Decimal:
    """What quarantine keeps from being promised."""
    where = [
        LotBalance.tenant_id == tenant_id,
        Lot.item_id == item,
        Lot.status == LotStatus.QUARANTINED.value,
    ]
    if warehouse is not None:
        where.append(LotBalance.warehouse_id == warehouse)
    found = db.scalar(
        select(func.sum(LotBalance.quantity_on_hand - LotBalance.quantity_reserved))
        .join(Lot, Lot.id == LotBalance.lot_id)
        .where(*where)
    )
    pieces = [
        Serial.tenant_id == tenant_id,
        Serial.item_id == item,
        Serial.status == SerialStatus.QUARANTINED.value,
        or_(Lot.id.is_(None), Lot.status != LotStatus.QUARANTINED.value),
    ]
    if warehouse is not None:
        pieces.append(Serial.warehouse_id == warehouse)
    one_by_one = db.scalar(
        select(func.count(Serial.id))
        .outerjoin(Lot, Lot.id == Serial.lot_id)
        .where(*pieces)
    )
    return Decimal(found or 0) + Decimal(one_by_one or 0)


def free_stock(
    db: Session, tenant_id: UUID, item: UUID, warehouse: UUID | None
) -> Decimal:
    """In one warehouse, or in all."""
    where = [StockBalance.tenant_id == tenant_id, StockBalance.item_id == item]
    if warehouse is not None:
        where.append(StockBalance.warehouse_id == warehouse)
    found = db.scalar(
        select(
            func.sum(StockBalance.quantity_on_hand - StockBalance.quantity_reserved)
        ).where(*where)
    )
    return Decimal(found or 0) - held_back(db, tenant_id, item, warehouse)


def free_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, Decimal]:
    return {
        row.id: free_stock(db, scope.tenant_id, row.item_id, row.warehouse_id)
        for row in db.scalars(
            select(StockBalance).where(
                StockBalance.tenant_id == scope.tenant_id,
                StockBalance.id.in_(list(ids)),
            )
        )
    }


__all__ = ["free_column", "free_stock", "held_back"]
