"""Where a vehicle is, read from whoever tracks it.

A module that keeps positions contributes to ``assets.vehicle_positions`` an
object with ``lines(ctx, vehicle)`` giving ``(label, text)``. Without one, or
with no tracker on the vehicle, nothing is shown."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_assets.models import Vehicle

VEHICLE_POSITIONS_POINT: Final = "assets.vehicle_positions"


def vehicle_positions(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    vehicle = ctx.db.get(Vehicle, UUID(record_id))
    if vehicle is None or vehicle.tenant_id != ctx.tenant_id or not vehicle.tracker_ref:
        return []
    lines: list[Entry] = []
    for part in active_contributions(VEHICLE_POSITIONS_POINT):
        source = part.target  # type: ignore[attr-defined]
        lines += [
            Entry(f"{part.code}:{n}", ctx.now, label, text)  # type: ignore[attr-defined]
            for n, (label, text) in enumerate(source.lines(ctx, vehicle))
        ]
    return lines[offset : offset + limit]


POSITIONS_SECTION = EntriesSection(
    "positions",
    LocalizedText("assets.section.vehicle_positions", "Position and trips"),
    vehicle_positions,
    read="assets.vehicle_position.read",
)
