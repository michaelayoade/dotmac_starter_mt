"""A sold order line starts a project, where a template is made for the item.

Keyed by the line, so it is made once however often the event arrives. The
order is told how far the project is (``sales.line_work``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import partner
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import Priority, ProjectStatus, TaskStatus
from dotmac_projects.definitions import ProjectType, TimeEntry
from dotmac_projects.models import Project, ProjectTask, ProjectTemplate
from dotmac_projects.project_offers import received
from dotmac_projects.records import target_due, working_days
from dotmac_projects.service import instantiate_template
from dotmac_projects.settings import SHOW_SOLD


def _made_for(db: Session, tenant_id: UUID, line_id: UUID) -> Project | None:
    return db.scalar(
        select(Project).where(
            Project.tenant_id == tenant_id, Project.order_line_id == line_id
        )
    )


#: ``(db, tenant_id, customer_account_id) -> person or company``, or ``None``.
CUSTOMER_PERSON_POINT: Final = "projects.customer_person"


#: ``(db, tenant_id, order_id, order_line_id) -> person or company``, or ``None``.
SALE_PERSON_POINT: Final = "projects.sale_person"


def _person(db: Session, tenant_id: UUID, account: object) -> UUID | None:
    """The order names the customer's account, not the person."""
    asked = partner(CUSTOMER_PERSON_POINT)
    if not account or asked is None:
        return None
    return asked(db, tenant_id, UUID(str(account)))


def line_sold(event: Any, db: Session) -> None:
    tenant_id = event.tenant_id
    said = event.payload
    ref = str(said.get("catalogue_ref") or "").strip()
    line_id = UUID(str(said["line_id"]))
    if not ref or _made_for(db, tenant_id, line_id) is not None:
        return
    template = db.scalar(
        select(ProjectTemplate).where(
            ProjectTemplate.tenant_id == tenant_id,
            ProjectTemplate.sold_ref == ref,
            ProjectTemplate.is_active.is_(True),
        )
    )
    if template is None:
        return
    customer = _person(db, tenant_id, said.get("customer_id"))
    now = datetime.now(UTC)
    # never the name staff write: the type's word, or nothing is shown
    sort = (
        db.get(ProjectType, template.project_type_id)
        if template.project_type_id
        else None
    )
    shown = resolve(db, SHOW_SOLD, tenant_id=tenant_id) is True
    project = Project(
        id=uuid4(),
        tenant_id=tenant_id,
        code=f"SO-{line_id.hex[:12].upper()}",
        name=str(said.get("description") or template.name)[:200],
        status=ProjectStatus.PLANNED.value,
        priority=Priority.NORMAL.value,
        starts_at=now,
        due_at=target_due(db, tenant_id, template.project_type_id, now),
        is_active=True,
        template_id=template.id,
        owner_id=template.owner_id,
        project_type_id=template.project_type_id,
        customer_id=customer,
        customer_sees=shown and sort is not None,
        customer_name=sort.name if sort else None,
        order_id=UUID(str(said["order_id"])),
        order_line_id=line_id,
    )
    db.add(project)
    db.flush()
    instantiate_template(
        db,
        tenant_id=tenant_id,
        project_id=project.id,
        template_id=template.id,
        after=working_days(db, tenant_id),
    )


def _begun(db: Session, tenant_id: UUID, project: Project) -> bool:
    """A step taken up, or an hour written, is work somebody has started."""
    taken_up = (
        TaskStatus.IN_PROGRESS.value,
        TaskStatus.REVIEW.value,
        TaskStatus.BLOCKED.value,
        TaskStatus.DONE.value,
    )
    for model, where in (
        (ProjectTask, ProjectTask.status.in_(taken_up)),
        (TimeEntry, TimeEntry.id.is_not(None)),
    ):
        if db.scalar(
            select(model.id)
            .where(model.tenant_id == tenant_id, model.project_id == project.id, where)
            .limit(1)
        ):
            return True
    return project.status not in (
        ProjectStatus.PLANNED.value,
        ProjectStatus.CANCELED.value,
    )


def line_cancelled(event: Any, db: Session) -> None:
    """One line was cancelled: a project nobody has started on is let go. One
    begun in the meantime is marked, and a person decides."""
    project = _made_for(db, event.tenant_id, UUID(str(event.payload["line_id"])))
    if project is None:
        return
    # locked first: a task just started is seen as started
    db.refresh(project, with_for_update=True)
    db.scalars(
        select(ProjectTask.id)
        .where(
            ProjectTask.tenant_id == event.tenant_id,
            ProjectTask.project_id == project.id,
        )
        .with_for_update()
    ).all()
    project.order_cancelled_at = project.order_cancelled_at or datetime.now(UTC)
    # one another application writes keeps its status: a person looks at it
    if not _begun(db, event.tenant_id, project) and not received(
        db, event.tenant_id, project.id
    ):
        # imported here: the manifest stands on this package
        from dotmac_projects.manifest import module

        # nobody pressed "Cancel": the sold line was cancelled
        with acting(db, module, Project, "cancel", cause="line_cancelled"):
            project.status = ProjectStatus.CANCELED.value
        with acting(db, module, ProjectTask, "cancel", cause="line_cancelled"):
            for task in db.scalars(
                select(ProjectTask)
                .where(
                    ProjectTask.tenant_id == event.tenant_id,
                    ProjectTask.project_id == project.id,
                    ProjectTask.status != TaskStatus.CANCELED.value,
                )
                .with_for_update()
            ):
                task.status = TaskStatus.CANCELED.value
    db.flush()


def order_cancelled(event: Any, db: Session) -> None:
    """Marks what the order's lines started; a person decides. Nothing is
    cancelled here."""
    rows = db.scalars(
        select(Project).where(
            Project.tenant_id == event.tenant_id,
            Project.order_id == UUID(str(event.payload["order_id"])),
            Project.order_line_id.is_not(None),
            Project.order_cancelled_at.is_(None),
        )
    )
    for row in rows:
        row.order_cancelled_at = datetime.now(UTC)
    db.flush()


class SoldLines:
    """An entry of ``sales.line_work``."""

    def state(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        project = _made_for(db, tenant_id, line_id)
        if project is None:
            return ""
        done = project.status == ProjectStatus.COMPLETED.value
        return "done" if done else "open"

    def started(self, db: Session, tenant_id: UUID, line_id: UUID) -> bool:
        project = _made_for(db, tenant_id, line_id)
        return project is not None and _begun(db, tenant_id, project)

    def delivery(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> str:
        """A sold thing with a project template is delivered by its project."""
        found = db.scalar(
            select(ProjectTemplate.id).where(
                ProjectTemplate.tenant_id == tenant_id,
                ProjectTemplate.sold_ref == str(catalogue_ref or "").strip(),
                ProjectTemplate.is_active.is_(True),
            )
        )
        return "delivers" if str(catalogue_ref or "").strip() and found else ""

    def bills_itself(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str
    ) -> bool:
        return False
