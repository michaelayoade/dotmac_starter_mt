"""Projects a fibre design may be drawn for."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import ProjectStatus
from dotmac_projects.models import Project

_OVER = (ProjectStatus.COMPLETED.value, ProjectStatus.CANCELED.value)


class BuildFor:
    def offered(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        rows = db.scalars(
            select(Project)
            .where(Project.tenant_id == tenant_id, Project.status.notin_(_OVER))
            .order_by(Project.code.desc())
            .limit(200)
        )
        return [(f"project:{row.id}", f"{row.code} {row.name}") for row in rows]
