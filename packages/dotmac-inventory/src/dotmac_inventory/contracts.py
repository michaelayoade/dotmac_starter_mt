"""Product-neutral commands and vocabularies for inventory operations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Final
from uuid import UUID

if TYPE_CHECKING:
    pass


class CostingMethod(StrEnum):
    WEIGHTED_AVERAGE = "weighted_average"
    FIFO = "fifo"
    SPECIFIC_IDENTIFICATION = "specific_identification"
    STANDARD_COST = "standard_cost"


class MovementKind(StrEnum):
    RECEIPT = "receipt"
    ISSUE = "issue"
    TRANSFER_OUT = "transfer_out"
    TRANSFER_IN = "transfer_in"
    ADJUSTMENT = "adjustment"


class ItemType(StrEnum):
    STOCK = "stock"
    NOT_STOCKED = "not_stocked"
    SERVICE = "service"
    SET = "set"


#: The kinds of item that have stock.
STOCKED = (ItemType.STOCK, ItemType.SET)


class DocumentKind(StrEnum):
    RECEIPT = "receipt"
    ISSUE = "issue"
    TRANSFER = "transfer"
    COUNT = "count"
    CORRECTION = "correction"
    #: Value only: a bill priced goods otherwise than they came in. Server made.
    PRICE = "price"


class DocumentStatus(StrEnum):
    DRAFT = "draft"
    BOOKED = "booked"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class ReservationStatus(StrEnum):
    RESERVED = "reserved"
    PARTIALLY_FULFILLED = "partially_fulfilled"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    #: A count found less than was held; what is left is still held.
    SHORT = "short"


#: Why a short reservation let go of what it held.
COUNTED_MISSING = "counted missing"


class LotStatus(StrEnum):
    AVAILABLE = "available"
    QUARANTINED = "quarantined"
    DEPLETED = "depleted"


class TakenBackAt(StrEnum):
    """What a returned piece is worth on the stock."""

    COST = "cost"
    NOTHING = "nothing"


#: Receipts of what had gone out: a returned issue, or one piece by its number.
RETURNED_ISSUE = "material_return"
RETURNED_PIECE = "device_return"
#: A broken piece, repaired and taken in at that moment.
REPAIRED_PIECE = "repaired_piece"
RETURN_CAUSES = (RETURNED_ISSUE, RETURNED_PIECE, REPAIRED_PIECE)


class SerialStatus(StrEnum):
    AVAILABLE = "available"
    ISSUED = "issued"
    QUARANTINED = "quarantined"
    #: Came back broken: known and placed, no quantity and no value.
    BROKEN = "broken"
    #: A broken one, thrown away.
    SCRAPPED = "scrapped"
    #: Out with somebody and not coming back.
    LOST = "lost"
    #: A broken one, sent back to the supplier it came from.
    SENT_BACK = "sent_back"
    #: Its receipt was reversed: it never came in.
    REMOVED = "removed"


#: What an issue names when it goes out because somebody bought the goods.
SOLD_CAUSE: Final = "sales_order_line"


@dataclass(frozen=True)
class ReservationCreate:
    item_id: UUID
    warehouse_id: UUID
    quantity: Decimal
    reservation_ref: str
    lot_id: UUID | None = None
    expires_at: datetime | None = None
    #: Whose line the reference is: this module's own, or the connection of
    #: another app.
    demand_source: str = "inventory"


@dataclass(frozen=True)
class ReservationCancel:
    reservation_id: UUID
    reason: str


@dataclass(frozen=True)
class ReservationExpire:
    reservation_id: UUID


__all__ = [
    "CostingMethod",
    "DocumentKind",
    "DocumentStatus",
    "ItemType",
    "LotStatus",
    "MovementKind",
    "ReservationCancel",
    "ReservationCreate",
    "ReservationExpire",
    "ReservationStatus",
    "SerialStatus",
]
