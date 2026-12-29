"""The count sheet: a draft count with a line for everything in a warehouse.

A line opens with what the books hold, so a line nobody touches changes
nothing; what moved since a line was saved is kept when the count is booked.
Lot- and serial-tracked items are counted on lines a person adds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import DocumentKind, DocumentStatus, LotStatus
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    StockBalance,
    StockDocument,
    StockDocumentLine,
    StockMovement,
    Warehouse,
)
from dotmac_inventory.posting import serials_named


def count_sheet(
    ctx: ListContext, warehouse_id: UUID, values: Mapping[str, Any]
) -> None:
    warehouse = ctx.db.get(Warehouse, warehouse_id)
    if warehouse is None or warehouse.tenant_id != ctx.tenant_id:
        raise ConflictError("The warehouse was not found.", code="blocked")
    waiting = ctx.db.scalar(
        select(StockDocument.id)
        .where(
            StockDocument.tenant_id == ctx.tenant_id,
            StockDocument.movement == DocumentKind.COUNT,
            StockDocument.status == DocumentStatus.DRAFT,
            StockDocument.from_warehouse == warehouse_id,
        )
        .limit(1)
    )
    if waiting is not None:
        raise ConflictError(
            "A count of this warehouse is already open.", code="blocked"
        )
    lines = _sheet_lines(ctx.db, ctx.tenant_id, warehouse_id)
    if not lines:
        raise ConflictError("Nothing is in this warehouse.", code="blocked")
    document = StockDocument(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        movement=DocumentKind.COUNT,
        happened_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        from_warehouse=warehouse_id,
    )
    ctx.db.add(document)
    ctx.db.flush()
    for number, (item, lot, held) in enumerate(lines, start=1):
        ctx.db.add(
            StockDocumentLine(
                tenant_id=ctx.tenant_id,
                document=document.id,
                line=number,
                item=item,
                lot=lot,
                quantity=max(held, Decimal(0)),
            )
        )
    ctx.db.flush()


def _sheet_lines(
    db: Session, tenant_id: UUID, warehouse_id: UUID
) -> list[tuple[UUID, UUID | None, Decimal]]:
    """One line for an item, or for each of its lots. A line of pieces starts
    without numbers: each found is scanned or typed. A lot in quarantine is not
    moved, so it is not on the sheet."""
    plain = db.execute(
        select(Item.sku, StockBalance.item_id, StockBalance.quantity_on_hand)
        .join(Item, Item.id == StockBalance.item_id)
        .where(
            StockBalance.tenant_id == tenant_id,
            StockBalance.warehouse_id == warehouse_id,
            Item.track_lots.is_(False),
            StockBalance.quantity_on_hand != 0,
        )
    ).all()
    lots = db.execute(
        select(Item.sku, Lot.item_id, Lot.id, Lot.code, LotBalance.quantity_on_hand)
        .join(Lot, Lot.id == LotBalance.lot_id)
        .join(Item, Item.id == Lot.item_id)
        .where(
            LotBalance.tenant_id == tenant_id,
            LotBalance.warehouse_id == warehouse_id,
            LotBalance.quantity_on_hand != 0,
            Lot.status != LotStatus.QUARANTINED.value,
        )
    ).all()
    found = [(sku, "", item, None, held) for sku, item, held in plain]
    found += [(sku, code, item, lot, held) for sku, item, lot, code, held in lots]
    return [(item, lot, held) for _, _, item, lot, held in sorted(found, key=_order)]


def _order(row: tuple[Any, ...]) -> tuple[str, str]:
    return row[0], row[1]


def difference_column(
    db: Session, scope: Any, ids: Iterable[UUID], viewer: Any
) -> dict[UUID, Decimal]:
    """For a count line: counted less what stood there when it was saved."""
    out: dict[UUID, Decimal] = {}
    found = db.execute(
        select(StockDocumentLine, StockDocument)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == scope.tenant_id,
            StockDocumentLine.id.in_(list(ids)),
            StockDocument.movement == DocumentKind.COUNT,
        )
    ).all()
    for line, document in found:
        if line.expected is not None:
            out[line.id] = line.quantity - line.expected
            continue
        if document.status != DocumentStatus.DRAFT:
            continue
        counted = line.quantity
        if line.serial_numbers:
            counted = Decimal(len(serials_named(line)))
        if line.lot is not None:
            held = db.scalar(
                select(LotBalance.quantity_on_hand).where(
                    LotBalance.tenant_id == scope.tenant_id,
                    LotBalance.lot_id == line.lot,
                    LotBalance.warehouse_id == document.from_warehouse,
                )
            )
            out[line.id] = counted - (held or Decimal(0))
            continue
        held = db.scalar(
            select(StockBalance.quantity_on_hand).where(
                StockBalance.tenant_id == scope.tenant_id,
                StockBalance.item_id == line.item,
                StockBalance.warehouse_id == document.from_warehouse,
            )
        )
        since = db.scalar(
            select(func.sum(StockMovement.quantity_delta)).where(
                StockMovement.tenant_id == scope.tenant_id,
                StockMovement.item_id == line.item,
                StockMovement.warehouse_id == document.from_warehouse,
                StockMovement.created_at > line.updated_at,
                StockMovement.quantity_delta != 0,
            )
        )
        out[line.id] = counted - (Decimal(held or 0) - Decimal(since or 0))
    return out


__all__ = ["count_sheet", "difference_column"]
