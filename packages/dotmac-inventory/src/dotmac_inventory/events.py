"""What the stock reads from other modules' events."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel


class SoldLineArgs(BaseModel):
    order_id: UUID
    line_id: UUID
    catalogue_ref: str | None = None
    quantity: Decimal = Decimal(0)


class CancelledArgs(BaseModel):
    order_id: UUID
    line_id: UUID | None = None
