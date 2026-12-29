"""Building requests a fibre design may be drawn for."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_qualification.models import BuildingRequest


class BuildFor:
    def offered(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        rows = db.scalars(
            select(BuildingRequest)
            .where(
                BuildingRequest.tenant_id == tenant_id,
                BuildingRequest.status == "approved",
            )
            .order_by(BuildingRequest.created_at.desc())
            .limit(200)
        )
        return [
            (
                f"building_request:{row.id}",
                f"Building request {str(row.id)[:8]}: {row.notes or ''}".strip(": "),
            )
            for row in rows
        ]
