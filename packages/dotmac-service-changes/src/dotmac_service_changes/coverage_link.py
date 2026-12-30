"""A move asks coverage at the new address by the rule of a new sale. Runs
exactly when service changes, sales and customers run."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_customers import addresses_seen
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_sales import coverage
from sqlalchemy.orm import Session

from dotmac_service_changes.ports import COVERAGE_POINT

CODE: Final = "service_changes_coverage"


def asked(
    db: Session, tenant_id: UUID, address_id: UUID | None, area_id: str | None
) -> tuple[str, str] | None:
    """The chosen address's area and pin, else the area picked with the street."""
    place: Any = area_id
    point = None
    if address_id is not None:
        seen = addresses_seen(tenant_id)
        row = db.execute(
            seen.where(seen.selected_columns.id == address_id)
        ).one_or_none()
        if row is not None:
            place = row.area_id
            if row.latitude is not None and row.longitude is not None:
                point = (float(row.latitude), float(row.longitude))
    if not place:
        return coverage.UNKNOWN, "The area of the new address is not known"
    said = coverage.ask(db, tenant_id, UUID(str(place)), point)
    return None if said is None else (said.reachable, said.reason)


module = ModuleManifest(
    code=CODE,
    version="0.1.0a1",
    core=False,
    joins=("service_changes", "sales", "customers"),
    job_package="dotmac_service_changes",
    effects=("none",),
    contributions=(Contribution(COVERAGE_POINT, Partner(CODE, asked)),),
)

__all__ = ["CODE", "asked", "module"]
