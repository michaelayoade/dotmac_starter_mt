"""Stock and customer devices tell one story: a serial number still in the store
is not given to a customer, and a device taken back returns to a shelf."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import Check, Contribution, Partner
from dotmac_kernel.identity import normalize_serial
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import SOLD_CAUSE, SerialStatus
from dotmac_inventory.models import (
    MovementSerial,
    Serial,
    StockDemand,
    StockDocument,
    StockDocumentLine,
    StockMovement,
)

_GONE = (
    SerialStatus.SCRAPPED.value,
    SerialStatus.LOST.value,
    SerialStatus.SENT_BACK.value,
)


def _in_the_store(db: Session, *, tenant_id: UUID, serial_number: str) -> str:
    held = db.scalar(
        select(Serial.id)
        .where(
            Serial.tenant_id == tenant_id,
            func.upper(func.trim(Serial.serial_number))
            == normalize_serial(serial_number),
            Serial.status.in_(
                (
                    SerialStatus.AVAILABLE.value,
                    SerialStatus.QUARANTINED.value,
                    SerialStatus.BROKEN.value,
                    # gone for good: never handed out again (D-631)
                    SerialStatus.SCRAPPED.value,
                    SerialStatus.LOST.value,
                    SerialStatus.SENT_BACK.value,
                )
            ),
        )
        .limit(1)
    )
    if held is None:
        return ""
    gone = db.get(Serial, held)
    if gone is not None and gone.status in _GONE:
        return "it was thrown away, sent back or written off"
    return "issue it from stock first"


def pieces_out(
    db: Session,
    tenant_id: UUID,
    serial_number: str,
    status: SerialStatus = SerialStatus.ISSUED,
) -> list[UUID]:
    """The pieces out under this number: the one written exactly so, else every
    one that differs only in capitals. More than one is nobody to act on."""
    where = (Serial.tenant_id == tenant_id, Serial.status == status.value)
    exact = list(
        db.scalars(
            select(Serial.id).where(
                *where, Serial.serial_number == serial_number.strip()
            )
        )
    )
    return exact or list(
        db.scalars(
            select(Serial.id).where(
                *where,
                func.upper(func.trim(Serial.serial_number))
                == normalize_serial(serial_number),
            )
        )
    )


def was_sold(db: Session, tenant_id: UUID, serial_number: str) -> bool:
    """Whether the piece is out because somebody bought it: it last went out
    for an order's line, or on a visit for a line whose goods it is."""
    out = pieces_out(db, tenant_id, serial_number)
    piece = db.get(Serial, out[0]) if len(out) == 1 else None
    if piece is None:
        return False  # not out, or nobody can tell which: not guessed as sold
    source = db.scalar(
        select(StockMovement.source_ref)
        .join(MovementSerial, MovementSerial.movement_id == StockMovement.id)
        .where(
            StockMovement.tenant_id == tenant_id,
            MovementSerial.serial_id == piece.id,
            StockMovement.quantity_delta < 0,
            StockMovement.reversal_of.is_(None),
        )
        .order_by(StockMovement.created_at.desc())
        .limit(1)
    )
    parts = str(source or "").split(":")
    if parts[0] != "stock_movement":
        return False
    issue = db.get(StockDocument, UUID(parts[1]))
    if issue is None or issue.tenant_id != tenant_id:
        return False
    if issue.caused_by_kind == SOLD_CAUSE:
        return True
    return bool(
        db.scalar(
            select(StockDemand.id)
            .join(
                StockDocumentLine,
                (StockDocumentLine.sold_line == StockDemand.line_id)
                & (StockDocumentLine.item == StockDemand.item),
            )
            .where(
                StockDemand.tenant_id == tenant_id,
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.document == issue.id,
                StockDocumentLine.item == piece.item_id,
            )
            .limit(1)
        )
    )


class _DeviceStock:
    """What the store does with a device taken back."""

    @staticmethod
    def take_back(*args: Any, **kwargs: Any) -> Any:
        # returns_in reads this module's manifest, so it is loaded when asked
        from dotmac_inventory.returns_in import DeviceStock

        return DeviceStock.take_back(*args, **kwargs)

    @staticmethod
    def sold(db: Session, tenant_id: UUID, serial_number: str) -> bool:
        return was_sold(db, tenant_id, serial_number)

    @staticmethod
    def expects(db: Session, tenant_id: UUID, serial_number: str) -> str:
        from dotmac_inventory.returns_in import DeviceStock

        return DeviceStock.expects(db, tenant_id, serial_number)

    @staticmethod
    def lost(*args: Any, **kwargs: Any) -> Any:
        from dotmac_inventory.returns_in import DeviceStock

        return DeviceStock.lost(*args, **kwargs)


# taken only where a module that keeps customers' devices is installed
CONTRIBUTIONS = (
    Contribution("pon_access.may_hand_out", Check("inventory", _in_the_store)),
    Contribution("pon_access.device_stock", Partner("inventory", _DeviceStock())),
)
