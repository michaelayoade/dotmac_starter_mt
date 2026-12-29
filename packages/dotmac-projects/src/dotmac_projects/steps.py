"""Who a template step goes to, and whether its document is there."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import TASK_DOCUMENTS_POINT, Doer, TaskDocuments
from dotmac_projects.models import Project, ProjectTask, ProjectTemplateTask


def holders(db: Session, tenant_id: UUID, role: str) -> Sequence[UUID]:
    """Active people who hold the role, by its code or name; longest first."""
    wanted = role.strip().lower()
    return db.scalars(
        select(PartyRoleGrant.party_id)
        .join(
            Role,
            (Role.id == PartyRoleGrant.role_id)
            & (Role.tenant_id == PartyRoleGrant.tenant_id),
        )
        .join(
            Party,
            (Party.id == PartyRoleGrant.party_id)
            & (Party.tenant_id == PartyRoleGrant.tenant_id),
        )
        .where(
            PartyRoleGrant.tenant_id == tenant_id,
            or_(func.lower(Role.slug) == wanted, func.lower(Role.name) == wanted),
            Party.is_active.is_(True),
        )
        .order_by(PartyRoleGrant.created_at, PartyRoleGrant.party_id)
    ).all()


def who_does(
    db: Session, project: Project, step: ProjectTemplateTask
) -> tuple[UUID | None, Sequence[UUID], str | None]:
    """The assignee, further helpers, and why it is not who the step asked for.
    The manager is the project's lead."""
    manager = project.owner_id
    doer = Doer(step.doer or Doer.NAMED.value)
    if doer is Doer.NAMED:
        if project.about_id is None or step.assignee_id != project.about_id:
            return step.assignee_id or manager, (), None
        # somebody named who the list is about doesn't sign it off alone
        missing = "It is about them."
    elif doer is Doer.MANAGER:
        missing = "There is no manager."
    elif doer is Doer.PERSON:
        if project.about_id is not None:
            return project.about_id, (), None
        missing = "The list is about nobody."
    else:
        role = (step.doer_role or "").strip()
        found = holders(db, project.tenant_id, role) if role else ()
        found = [one for one in found if one != project.about_id]
        if found:
            return found[0], tuple(dict.fromkeys(found[1:])), None
        missing = f"Nobody holds the role {role}." if role else "No role is named."
    if manager is None:
        return None, (), f"{missing} There is no manager: nobody has it."
    if doer is Doer.MANAGER:
        return manager, (), None
    return manager, (), f"{missing} The manager has it."


def document_missing(db: Session, task: ProjectTask) -> str | None:
    """Why the task can't be done for want of its document."""
    if not task.document or task.document_optional:
        return None
    asked = [
        one
        for one in active_contributions(TASK_DOCUMENTS_POINT)
        if isinstance(one, TaskDocuments)
    ]
    if len(asked) != 1:
        return "Its document can't be collected: files are not set up."
    if asked[0].held(db, task.tenant_id, task.id):
        return None
    return f"Add the document first: {task.document}."
