"""Booking what a bill says goods cost, where it differs from how they came in.

One movement for one bill (D-55): made and booked here, reversed only with it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.commands import DONE, Command, Ground, Key, run_command
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select

from dotmac_inventory.actions import book_difference, reverse_movement, undoing
from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_inventory.intake import RECORD_BOOK, RECORD_DIFFERENCE, RECORD_REVERSE
from dotmac_inventory.models import Item, StockDocument, StockDocumentLine
from dotmac_inventory.posting import PRICE_CAUSE
from dotmac_inventory.requests import _draft, book_movement


@dataclass(frozen=True)
class PriceLine:
    item_id: UUID
    quantity: Decimal
    #: Billed less booked, for one piece.
    difference: Decimal
    lot_code: str | None
    warehouse_id: UUID
    #: "Received, not yet billed" of the deliveries; None: the one set today.
    intake_account: UUID | None = None


def draft_price_difference(
    ctx: ListContext, day: date, lines: Sequence[PriceLine]
) -> UUID:
    """The movement as a draft, so that it can be named to a command that books
    after itself; `book_price_draft` books it for its bill."""
    said = []
    for line in lines:
        item = ctx.db.get(Item, line.item_id)
        assert item is not None
        said.append(
            {
                "item": item.id,
                "quantity": line.quantity,
                "unit_cost": line.difference,
                "currency_code": item.currency_code,
                "lot_code": line.lot_code if item.track_lots else None,
            }
        )
    document_id = _draft(
        ctx,
        DocumentKind.PRICE,
        PRICE_CAUSE,
        said,
        to_warehouse=lines[0].warehouse_id,
    )
    document = ctx.db.get(StockDocument, document_id)
    assert document is not None
    document.happened_on = day
    # the draft's lines are in the order they were said
    made = ctx.db.scalars(
        select(StockDocumentLine)
        .where(
            StockDocumentLine.tenant_id == ctx.tenant_id,
            StockDocumentLine.document == document_id,
        )
        .order_by(StockDocumentLine.line)
    ).all()
    for row, line in zip(made, lines, strict=True):
        row.intake_account = line.intake_account
    ctx.db.flush()
    return document_id


def book_price_draft(
    ctx: ListContext,
    document_id: UUID,
    bill_id: UUID,
    *,
    ground: Ground | None = None,
) -> None:
    document = ctx.db.get(StockDocument, document_id)
    assert document is not None
    document.caused_by = str(bill_id)
    ctx.db.flush()
    key = Key("form", f"price:{bill_id}")
    if ground is None:
        answer = book_movement(ctx, document_id, key=key)
    else:  # a price movement is never a count or an answer to a request
        answer = run_command(ctx, RECORD_BOOK, Act(document_id), key, ground=ground)
    if answer.outcome != DONE:
        raise ConflictError("The price difference was not booked.", code="blocked")


def price_booking_calls(document_id: UUID) -> list[tuple[Command, Act]]:
    """What `book_price_draft` runs, for a command's ``first=``."""
    return [(RECORD_BOOK, Act(document_id))]


def _booked(ctx: ListContext, bill_id: UUID) -> list[UUID]:
    return list(
        ctx.db.scalars(
            select(StockDocument.id).where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.caused_by_kind == PRICE_CAUSE,
                StockDocument.caused_by == str(bill_id),
                StockDocument.status == DocumentStatus.BOOKED,
            )
        )
    )


def price_undo_calls(
    ctx: ListContext, bill_id: UUID, *, reason: str, day: date
) -> list[tuple[Command, Act]]:
    """What `undo_price_difference` runs, for a command's ``first=``."""
    return [
        (command, Act(document_id, reason=reason, day=day))
        for document_id in _booked(ctx, bill_id)
        for command in (RECORD_REVERSE, RECORD_DIFFERENCE)
    ]


def undo_price_difference(
    ctx: ListContext,
    bill_id: UUID,
    *,
    reason: str,
    day: date,
    ground: Ground | None = None,
) -> None:
    key = Key("form", f"price:{bill_id}:undo")
    for document_id in _booked(ctx, bill_id):
        with undoing(PRICE_CAUSE, bill_id):
            if ground is None:
                reverse_movement(ctx, document_id, key=key, reason=reason, day=day)
                continue
            act = Act(document_id, reason=reason, day=day, values={})
            with conflict_savepoint(ctx.db):
                answer = run_command(ctx, RECORD_REVERSE, act, key, ground=ground)
                if answer.outcome == DONE:
                    book_difference(
                        ctx,
                        document_id,
                        key=key,
                        reason=reason,
                        day=day,
                        command=RECORD_DIFFERENCE,
                        ground=ground,
                    )


__all__ = [
    "PriceLine",
    "book_price_draft",
    "draft_price_difference",
    "price_booking_calls",
    "price_undo_calls",
    "undo_price_difference",
]
