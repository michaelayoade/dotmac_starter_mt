"""A sold line names a customer account; a project names the person or company
behind it. Runs exactly while both modules run.

What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from dotmac_customers import party_of
from dotmac_customers.timeline import TIMELINE_POINT, Account, Moment, Source
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.models import Project
from dotmac_projects.sold import CUSTOMER_PERSON_POINT


def _projects(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    """A project names the person or company, not the account."""
    if a.party_id is None:
        return ()
    rows = db.execute(
        select(Project.id, Project.created_at, Project.name, Project.status)
        .where(Project.tenant_id == a.tenant_id, Project.customer_id == a.party_id)
        .order_by(Project.created_at.desc(), Project.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(str(key), when, name, str(status).replace("_", " "))
        for key, when, name, status in rows
    )


PROJECTS: Final = Source("projects.projects", "project", "Project", _projects)


def person_of(db: Session, tenant_id: UUID, account_id: UUID) -> UUID | None:
    return party_of(db, tenant_id, account_id)


module = ModuleManifest(
    code="projects_customers",
    version="0.1.0",
    joins=("projects", "customers"),
    effects=("none",),
    contributions=(
        Contribution(CUSTOMER_PERSON_POINT, Partner("projects_customers", person_of)),
        Contribution(TIMELINE_POINT, Partner("projects.projects", PROJECTS)),
    ),
)

__all__ = ["module", "person_of"]
