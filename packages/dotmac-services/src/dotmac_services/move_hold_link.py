"""Until when the address set aside for a move is held, as service changes says.
Runs exactly when services and service changes both run."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.requests import hold_ends
from sqlalchemy.orm import Session

from dotmac_services.ports import HOLD_UNTIL_POINT


def hold_until(db: Session, tenant_id: UUID, request_id: UUID) -> datetime | None:
    row = db.get(ServiceChangeRequest, request_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    return hold_ends(db, row)


module = ModuleManifest(
    code="services_move_hold",
    version="0.1.0",
    joins=("services", "service_changes"),
    effects=("none",),
    contributions=(
        Contribution(HOLD_UNTIL_POINT, Partner("services_move_hold", hold_until)),
    ),
)

__all__ = ["hold_until", "module"]
