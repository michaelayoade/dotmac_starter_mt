"""A wish to be served, carried to a project. Runs exactly when projects and
qualification run; a person presses, nothing makes a project by itself."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import ProjectCreate
from dotmac_projects.models import Project
from dotmac_projects.service import create_project

CODE = "projects_building_wishes"


def project_for(
    db: Session, tenant_id: UUID, actor_id: UUID, request_id: UUID, name: str
) -> str | None:
    """One project per wish: its code says which. ``None``: there already."""
    code = f"BR-{request_id.hex[:12].upper()}"
    held = db.scalar(
        select(Project.id).where(Project.tenant_id == tenant_id, Project.code == code)
    )
    if held is not None:
        return None
    create_project(
        db,
        tenant_id=tenant_id,
        command=ProjectCreate(code=code, name=name, created_by_id=actor_id),
    )
    return code


module = ModuleManifest(
    code=CODE,
    version="0.1.0a1",
    core=False,
    joins=("projects", "qualification"),
    job_package="dotmac_projects",
    effects=("none",),
    contributions=(Contribution("qualification.projects", Partner(CODE, project_for)),),
)

__all__ = ["module", "project_for"]
