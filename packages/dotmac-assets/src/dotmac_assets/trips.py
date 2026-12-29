"""Making a vehicle booking, and whether the vehicle is free for it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import (
    BookingStatus,
    Vehicle,
    VehicleBooking,
    VehicleStatus,
)

_HELD = (BookingStatus.APPROVED.value, BookingStatus.OUT.value)


def why_not_free(
    db: Session,
    tenant_id: UUID,
    vehicle: Any,
    starts_at: datetime,
    ends_at: datetime,
    but: UUID | None = None,
) -> str | None:
    """Why this vehicle can't be had for that time. Lock the vehicle first."""
    if vehicle.driver_id is not None:
        return "The vehicle has a regular driver."
    if vehicle.status != VehicleStatus.ACTIVE:
        return "The vehicle is not in service."
    query = select(VehicleBooking.id).where(
        VehicleBooking.tenant_id == tenant_id,
        VehicleBooking.vehicle_id == vehicle.id,
        VehicleBooking.status.in_(_HELD),
        VehicleBooking.starts_at < ends_at,
        VehicleBooking.ends_at > starts_at,
    )
    if but is not None:
        query = query.where(VehicleBooking.id != but)
    if db.scalar(query.limit(1)) is not None:
        return "The vehicle is already booked for that time."
    return None


def book_vehicle(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    starts_at, ends_at = values["starts_at"], values["ends_at"]
    if ends_at <= starts_at:
        raise BadRequestError("It ends after it starts.")
    if starts_at < ctx.now:
        raise BadRequestError("That time has passed.")
    vehicle = ctx.db.scalar(
        select(Vehicle)
        .where(
            Vehicle.tenant_id == ctx.tenant_id,
            Vehicle.id == UUID(str(values["vehicle_id"])),
        )
        .with_for_update()
    )
    if vehicle is None:
        raise NotFoundError("The vehicle was not found.")
    if reason := why_not_free(ctx.db, ctx.tenant_id, vehicle, starts_at, ends_at):
        raise ConflictError(reason, code="blocked")
    ctx.db.add(
        VehicleBooking(
            id=record_id,
            tenant_id=ctx.tenant_id,
            vehicle_id=vehicle.id,
            person_id=UUID(str(values["person_id"])),
            starts_at=starts_at,
            ends_at=ends_at,
            purpose=values["purpose"],
            destination=values.get("destination"),
            expected_km=values.get("expected_km"),
        )
    )
    ctx.db.flush()
    return record_id
