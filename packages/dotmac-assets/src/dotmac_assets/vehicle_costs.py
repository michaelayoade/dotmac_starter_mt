"""What one vehicle has cost and drunk, read from whoever holds the money.

Each module that spends on a vehicle contributes to ``assets.vehicle_costs``
an object with ``label``, ``right`` and ``totals(ctx, vehicle_id)`` giving
``(currency, amount)``, and says its own total; an amount is offered by one
module only."""

from __future__ import annotations

from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.point_calls import say_missing
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_assets.models import Vehicle, VehicleFuel

VEHICLE_COSTS_POINT: Final = "assets.vehicle_costs"


def vehicle_costs(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    vehicle_id = UUID(record_id)
    lines: list[Entry] = []
    spent: dict[str, Decimal] = {}
    say_missing(VEHICLE_COSTS_POINT)
    for part in active_contributions(VEHICLE_COSTS_POINT):
        source = part.target  # type: ignore[attr-defined]
        if not ctx.can(source.right):
            lines.append(
                Entry(
                    f"{part.code}:hidden",  # type: ignore[attr-defined]
                    ctx.now,
                    source.label,
                    "Not in this total: you don't have the right to see it.",
                )
            )
            continue
        for money, amount in source.totals(ctx, vehicle_id):
            spent[money] = spent.get(money, Decimal(0)) + amount
            lines.append(
                Entry(
                    f"{part.code}:{money}",  # type: ignore[attr-defined]
                    ctx.now,
                    source.label,
                    f"{money} {amount:,.2f}",
                )
            )
    lines += [
        Entry(f"all:{money}", ctx.now, "All costs", f"{money} {amount:,.2f}")
        for money, amount in sorted(spent.items())
    ]
    if ctx.can("assets.vehicle_fuel.read"):
        litres = ctx.db.scalar(
            select(func.sum(VehicleFuel.litres)).where(
                VehicleFuel.tenant_id == ctx.tenant_id,
                VehicleFuel.vehicle_id == vehicle_id,
            )
        )
        if litres:
            lines.append(Entry("fuel", ctx.now, "Fuel filled", f"{litres:,.1f} l"))
    return lines[offset : offset + limit]


COSTS_SECTION = EntriesSection(
    "costs",
    LocalizedText("assets.section.vehicle_costs", "Costs and fuel"),
    vehicle_costs,
    read="assets.vehicle.read",
)


def driven_by(
    db: Session, tenant_id: UUID, person_id: UUID, ids: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    """``(id, plate)`` of the vehicles a person drives, and no other of the
    register."""
    query = select(Vehicle.id, Vehicle.plate).where(
        Vehicle.tenant_id == tenant_id, Vehicle.driver_id == person_id
    )
    if ids:
        query = query.where(Vehicle.id.in_([UUID(item) for item in ids]))
    found = db.execute(query.order_by(Vehicle.plate))
    return [(str(row.id), str(row.plate)) for row in found]
