"""The projects as a list another application reads through the integrator: the
number, the name, the status and the days. No people, customer or money. A job
keeps the list up to date from the projects."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_projects.models import Project, ProjectShare
from dotmac_projects.project_offers import matched
from dotmac_projects.records import private_projects

RESOURCE: Final = "projects"
READ_SCOPE: Final = "projects.project_share.read"
_DAYS: Final = ("starts_on", "due_on", "completed_on")
_FIELDS: Final = frozenset({"number", "name", "status", *_DAYS})
#: What the job may change on a row that is there.
_KEPT: Final = ("number", "name", "status", *_DAYS, "deleted_at")


def _said(row: Any) -> Mapping[str, Any]:
    days = {name: getattr(row, name) for name in _DAYS}
    return {
        "number": row.number,
        "name": row.name,
        "status": row.status,
        **{name: day.isoformat() if day else None for name, day in days.items()},
    }


# The list another application reads. A job keeps it, and no page shows it.
existing(
    ProjectShare,
    kind(
        "project_share",
        "Project told to another application",
        read=READ_SCOPE,
        change=READ_SCOPE,
        lifecycle=none("kept by a job from the projects"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("The other application is told what has gone."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("projects.project_share",),
    ),
    name=text("Name", 200, uses=Use.LIST),
)

DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ProjectShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def refresh(db: Any, tenant_id: Any) -> int:
    """Bring the list up to the projects; how many there are."""
    zone = company_zone(db, tenant_id)
    # one writer per record: what another application writes is not offered back
    theirs = matched(db, tenant_id)
    # a private list is never told; one told before goes as a removed one does
    kept_back = select(Project.id).where(
        Project.tenant_id == tenant_id, private_projects()
    )
    theirs = theirs | set(db.scalars(kept_back))
    found = [
        project
        for project in db.scalars(
            select(Project).where(Project.tenant_id == tenant_id)
        ).all()
        if project.id not in theirs
    ]
    held = {
        row.id: row
        for row in db.scalars(
            select(ProjectShare).where(ProjectShare.tenant_id == tenant_id)
        ).all()
    }
    kept_ids = {project.id for project in found if project.is_active}
    # removed, or matched to another application after it was listed: told as
    # gone, never just dropped, and back by itself where that is undone
    for share_id, row in held.items():
        if share_id not in kept_ids and row.deleted_at is None:
            row.deleted_at = datetime.now(UTC)
    found = [project for project in found if project.is_active]
    for project in found:
        starts, due, completed = (
            at.astimezone(zone).date() if at else None
            for at in (project.starts_at, project.due_at, project.completed_at)
        )
        now = ProjectShare(
            id=project.id,
            tenant_id=tenant_id,
            number=project.code,
            name=project.name,
            status=project.status,
            starts_on=starts,
            due_on=due,
            completed_on=completed,
            deleted_at=None,  # one that was removed is brought back
        )
        was = held.get(project.id)
        if was is None:
            db.add(now)
        # an unchanged row is not written, so the version stays
        elif any(getattr(was, n) != getattr(now, n) for n in _KEPT):
            db.merge(now)
    db.flush()
    return len(found)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"projects": refresh(db, scope.tenant_id)})


__all__ = ["DECLARATION", "READ_SCOPE", "RESOURCE", "refresh", "router"]
