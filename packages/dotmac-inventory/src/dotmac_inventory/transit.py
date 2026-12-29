"""A transfer in two steps: sent, then received.

The goods are held in the store chosen for goods on the way. Sending books the
transfer into it and drafts the arrival; the receiving store books what came.
What never came is written off by its own draft correction.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_inventory.models import StockDocument, StockDocumentLine, Warehouse

#: The cause of an arrival and of a loss: each line names the line sent.
TRANSIT = "transit"


def transit_store(db: Session, tenant_id: UUID) -> UUID:
    found = db.scalar(
        select(Warehouse.id).where(
            Warehouse.tenant_id == tenant_id,
            Warehouse.holds_transit,
            Warehouse.is_active,
        )
    )
    if not found:
        raise ConflictError(
            "Choose a store that holds goods on the way first.", code="blocked"
        )
    return found


def answered(db: Session, tenant_id: UUID, line_ids: list[UUID]) -> dict[str, Decimal]:
    """Of each line sent: what has arrived or been written off."""
    found = db.execute(
        select(
            StockDocumentLine.cause_line,
            func.sum(func.abs(StockDocumentLine.quantity)),
        )
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
            StockDocument.tenant_id == tenant_id,
            StockDocument.caused_by_kind == TRANSIT,
            StockDocument.status == DocumentStatus.BOOKED,
        )
        .group_by(StockDocumentLine.cause_line)
    ).all()
    return {str(line): Decimal(quantity) for line, quantity in found}


def answering(db: Session, tenant_id: UUID, line_ids: list[UUID]) -> list[Any]:
    """The arrivals and losses that name these lines, whatever their state:
    (id, status)."""
    return list(
        db.execute(
            select(StockDocument.id, StockDocument.status)
            .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.caused_by_kind == TRANSIT,
                StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
            )
            .distinct()
        ).all()
    )


def _document(ctx: ListContext, document_id: UUID) -> Any:
    document = ctx.db.get(StockDocument, document_id)
    if document is None or document.tenant_id != ctx.tenant_id:
        raise ConflictError("No such movement.", code="blocked")
    return document


def _lines(ctx: ListContext, document_id: UUID) -> list[Any]:
    return list(
        ctx.db.scalars(
            select(StockDocumentLine)
            .where(
                StockDocumentLine.tenant_id == ctx.tenant_id,
                StockDocumentLine.document == document_id,
            )
            .order_by(StockDocumentLine.line)
        )
    )


def _line_of(line: Any, quantity: Decimal) -> dict[str, Any]:
    """What the line sent names goes with it, typed or chosen from the list."""
    return {
        "item": line.item,
        "quantity": quantity,
        "cause_line": str(line.id),
        "lot": line.lot,
        "lot_code": line.lot_code,
        "serial": line.serial,
        "serial_numbers": line.serial_numbers,
    }


def still_named(line: Any, done: list[str]) -> str | None:
    """The serial numbers of a sent line that no booked arrival or loss names."""
    gone = {number for text in done for number in _numbers(text)}
    left = [number for number in _numbers(line.serial_numbers) if number not in gone]
    return "\n".join(left) or None


def _numbers(text: str | None) -> list[str]:
    parts = (text or "").replace(",", "\n").splitlines()
    return [part.strip() for part in parts if part.strip()]


def _answered_numbers(
    db: Session, tenant_id: UUID, line_ids: list[UUID]
) -> dict[str, list[str]]:
    found = db.execute(
        select(StockDocumentLine.cause_line, StockDocumentLine.serial_numbers)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_([str(x) for x in line_ids]),
            StockDocument.tenant_id == tenant_id,
            StockDocument.caused_by_kind == TRANSIT,
            StockDocument.status == DocumentStatus.BOOKED,
        )
    ).all()
    out: dict[str, list[str]] = {}
    for line, text in found:
        if text:
            out.setdefault(str(line), []).append(text)
    return out


def send(ctx: ListContext, document_id: UUID, values: Mapping[str, Any]) -> None:
    """A draft transfer leaves: booked into the store of goods on the way, with
    a draft arrival for the store it goes to."""
    from dotmac_inventory.requests import _draft, book_movement

    document = _document(ctx, document_id)
    way = transit_store(ctx.db, ctx.tenant_id)
    if (
        document.movement != DocumentKind.TRANSFER
        or document.status != DocumentStatus.DRAFT
        or document.caused_by_kind == TRANSIT
        or document.to_warehouse in (None, way)
        or document.from_warehouse == way
    ):
        raise ConflictError("Only a draft transfer can be sent.", code="blocked")
    with conflict_savepoint(ctx.db):
        lines = [_line_of(x, x.quantity) for x in _lines(ctx, document_id)]
        _draft(
            ctx,
            DocumentKind.TRANSFER,
            TRANSIT,
            lines,
            project_id=document.project_id,
            from_warehouse=way,
            to_warehouse=document.to_warehouse,
        )
        document.to_warehouse = way
        ctx.db.flush()
        book_movement(ctx, document_id, key=Key("form", f"send:{document_id}"))


def _left(ctx: ListContext, document_id: UUID) -> tuple[Any, list[dict[str, Any]]]:
    """A sent transfer and what of it has neither arrived nor been written off.

    It is known as sent by its arrivals and losses, not by today's choice of
    store, so changing the choice strands nothing."""
    document = _document(ctx, document_id)
    lines = _lines(ctx, document_id)
    ids = [x.id for x in lines]
    if (
        document.movement != DocumentKind.TRANSFER
        or document.status != DocumentStatus.BOOKED
        or document.caused_by_kind == TRANSIT
        or not answering(ctx.db, ctx.tenant_id, ids)
    ):
        raise ConflictError("Only a sent transfer is on the way.", code="blocked")
    waiting = ctx.db.scalar(
        select(StockDocument.id)
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .where(
            StockDocument.tenant_id == ctx.tenant_id,
            StockDocumentLine.cause_line.in_([str(x) for x in ids]),
            StockDocument.caused_by_kind == TRANSIT,
            StockDocument.status == DocumentStatus.DRAFT,
        )
        .limit(1)
    )
    if waiting is not None:
        raise ConflictError(
            "Book or cancel the draft arrival or loss first.", code="blocked"
        )
    done = answered(ctx.db, ctx.tenant_id, ids)
    named = _answered_numbers(ctx.db, ctx.tenant_id, ids)
    left = []
    for x in lines:
        rest = x.quantity - done.get(str(x.id), Decimal(0))
        if rest <= 0:
            continue
        line = _line_of(x, rest)
        if x.serial_numbers:
            # only the pieces still on the way, and no single chosen one
            line["serial"] = None
            line["serial_numbers"] = still_named(x, named.get(str(x.id), []))
        left.append(line)
    if not left:
        raise ConflictError("Nothing is on the way.", code="blocked")
    return document, left


def receive_rest(
    ctx: ListContext, document_id: UUID, values: Mapping[str, Any]
) -> None:
    """A draft arrival of what is still on the way. The store it goes to is the
    one of the first arrival."""
    from dotmac_inventory.requests import _draft

    document, left = _left(ctx, document_id)
    destination = ctx.db.scalar(
        select(StockDocument.to_warehouse)
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .where(
            StockDocument.tenant_id == ctx.tenant_id,
            StockDocumentLine.cause_line.in_([x["cause_line"] for x in left]),
            StockDocument.caused_by_kind == TRANSIT,
            StockDocument.movement == DocumentKind.TRANSFER,
        )
        .limit(1)
    )
    if destination is None:
        raise ConflictError("Nothing says where it was going.", code="blocked")
    _draft(
        ctx,
        DocumentKind.TRANSFER,
        TRANSIT,
        left,
        project_id=document.project_id,
        from_warehouse=document.to_warehouse,
        to_warehouse=destination,
    )


def lost_on_the_way(
    ctx: ListContext, document_id: UUID, values: Mapping[str, Any]
) -> None:
    """A draft correction that takes what never came out of the books."""
    from dotmac_inventory.requests import _draft

    document, left = _left(ctx, document_id)
    drafted = _draft(
        ctx,
        DocumentKind.CORRECTION,
        TRANSIT,
        [{**x, "quantity": -x["quantity"]} for x in left],
        from_warehouse=document.to_warehouse,
    )
    ctx.db.get(
        StockDocument, drafted
    ).explanation = f"Lost on the way: {document.number}"
    ctx.db.flush()


__all__ = [
    "TRANSIT",
    "answered",
    "answering",
    "lost_on_the_way",
    "receive_rest",
    "send",
    "transit_store",
]
