"""Work orders another application keeps, read through the integrator.

An application that receives them composes ``with_their_work(module)``. The rows
are its own read-only copy: nothing is made from them, nothing is booked on them
here, and only that application changes them. A record that is removed there is
marked, not deleted. Nothing here imports the integrator or the projects.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    STAFF,
    DatasetQuery,
    Use,
    Viewer,
    installed_record,
)
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    day,
    existing,
    flag,
    kept,
    kind,
    none,
    reference,
    text,
)
from sqlalchemy import select

from dotmac_work_orders.models import TheirVisit

_READER: Final = Viewer(UUID(int=0), lambda _: True, STAFF, system=True)
READ_RIGHT: Final = "work_orders.their_visit.read"
_SIZES: Final = (("number", 80), ("kind", 80), ("status", 40))


existing(
    TheirVisit,
    kind(
        "their_visit",
        "Work order there",
        read=READ_RIGHT,
        change=READ_RIGHT,
        lifecycle=none("as the other application last said it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Work orders there",
        ends=kept("What another application sent is kept."),
        no_import="only the other application adds these",
        no_export="the other application's records are taken out there",
        made_by=("dotmac_work_orders.their_work:take",),
    ),
    number=text("Number", 80, uses=Use.LIST | Use.SEARCH),
    visit_kind=text("Sort", 80, uses=Use.LIST | Use.FILTER),
    their_status=text("Status there", 40, uses=Use.LIST | Use.FILTER),
    planned_on=day("Planned", uses=Use.LIST | Use.FILTER),
    done_on=day("Done", uses=Use.LIST),
    project_id=reference(
        "Project",
        why="ours, where the integrator has matched theirs",
        of="projects.project",
        kept="project_name",
        uses=Use.PAGE | Use.FILTER,
    ),
    project_number=text("Project number", 40, uses=Use.LIST | Use.SEARCH),
    project_name=text("Project name", 200, uses=Use.LIST),
    removed=flag("Removed there", False, uses=Use.LIST | Use.FILTER),
    source=text("From", 120, uses=Use.LIST | Use.FILTER),
)


def take(db: Any, record: Any) -> Any:
    """The flow's row, kept as said; ``None`` where there is nothing to keep.
    Older news than what is held never reaches this: the integrator drops it."""
    said = record.payload
    row = db.scalar(
        select(TheirVisit)
        .where(
            TheirVisit.tenant_id == record.tenant_id,
            TheirVisit.source == str(said["source_application"]),
            TheirVisit.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if said.get("deleted"):
        if row is not None:
            row.removed = True
            row.read_at = datetime.now(UTC)
            db.flush()
        return row
    sent = said["record"]
    words = {name: str(sent.get(name) or "")[:size] or None for name, size in _SIZES}
    if row is None:
        row = TheirVisit(
            tenant_id=record.tenant_id,
            source=str(said["source_application"]),
            other_id=str(said["id"]),
        )
        db.add(row)
    row.number = words["number"] or "Unnumbered"
    row.visit_kind, row.their_status = words["kind"], words["status"]
    row.planned_on, row.done_on = (
        date.fromisoformat(sent[name]) if sent.get(name) else None
        for name in ("planned_on", "done_on")
    )
    row.their_project = str(sent["project"])[:80] if sent.get("project") else None
    row.removed = False
    row.read_at = datetime.now(UTC)
    db.flush()
    return row


def ours(db: Any, tenant_id: UUID, matched: set[str]) -> Any:
    """Our project for theirs: ``matched`` are our ids for it. Nothing is
    guessed: none, or two that differ, is no project."""
    if len(matched) != 1:
        return None
    wanted = UUID(next(iter(matched)))
    data = installed_record("projects.project")
    if data is None:
        return None
    # projects' own reader, as a box of this module chooses: a list that is
    # somebody's private one is no row here (D-1783)
    page = data.reader.page(
        db,
        TenantScope(tenant_id),
        DatasetQuery(
            _READER,
            ("id", "code", "name"),
            {},
            None,
            1,
            ids=(str(wanted),),
            road=Use.LIST,
            chooses_for="work_orders",
        ),
    )
    if not page.rows:
        return None
    # a reader says a number as text
    return SimpleNamespace(**{**page.rows[0], "id": wanted})


def set_project(row: Any, project: Any) -> bool:
    """Name the project on the row. True where changed."""
    was = (row.project_id, row.project_number, row.project_name)
    now = (None, None, None)
    if project is not None:
        now = (project.id, project.code, project.name)
    if was == now:
        return False
    row.project_id, row.project_number, row.project_name = now
    return True


__all__ = ["READ_RIGHT", "ours", "set_project", "take"]
