"""Who has which vehicle when: the bookings on the planning page."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import Party
from dotmac_kernel.page_types import Planning, nav_item, page_slot
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.models import BookingStatus, VehicleBooking

_OVER = (BookingStatus.REJECTED, BookingStatus.CANCELLED, BookingStatus.NO_SHOW)


def _people(db: Session, tenant_id: UUID) -> list[tuple[Any, str, str]]:
    """Whoever has a booking that stands."""
    booked = select(VehicleBooking.person_id).where(
        VehicleBooking.tenant_id == tenant_id,
        VehicleBooking.status.not_in([x.value for x in _OVER]),
    )
    found = db.execute(
        select(Party.id, Party.display_name)
        .where(Party.tenant_id == tenant_id, Party.id.in_(booked))
        .order_by(Party.display_name)
    )
    return [(key, str(name), "") for key, name in found]


PLAN: Final = Planning(
    code="assets.booking_plan",
    title=LocalizedText("assets.booking_plan.title", "Vehicle booking plan"),
    address="/assets/booking-plan",
    read="assets.vehicle_booking.read",
    list_code="assets.vehicle_booking",
    start="starts_at",
    who="person_id",
    actions=("approve", "reject", "cancel", "take_out", "bring_back"),
    shown=("purpose", "vehicle_id", "status"),
    people=_people,
    left_out=tuple({"status": x.value} for x in _OVER),
)

router = APIRouter(tags=["web"])
page_slot(router, PLAN)

SURFACE: Final = WebSurfaceContribution(
    code="booking_plan",
    facet="staff_admin",
    routers=(router,),
    pages=(PLAN.web_page,),
    navigation=(nav_item(PLAN, order=199),),
    supported_ui_contract_versions=frozenset({1}),
)
