"""Purchases another application made for our projects, read through the
integrator.

An application that receives them composes ``with_their_purchasing(module)``.
The rows are a read-only copy: nothing is ordered, received or booked from them,
and only that application changes them. An order it stops telling is marked,
not deleted. Nothing here imports the integrator or the projects.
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

from dotmac_procurement.models import TheirOrder

_READER: Final = Viewer(UUID(int=0), lambda _: True, STAFF, system=True)
READ_RIGHT: Final = "procurement.their_order.read"


existing(
    TheirOrder,
    kind(
        "their_order",
        "Purchase there",
        read=READ_RIGHT,
        change=READ_RIGHT,
        lifecycle=none("as the other application last said it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Purchasing there",
        ends=kept("What another application sent is kept."),
        no_import="only the other application adds these",
        no_export="the other application's records are taken out there",
        made_by=("dotmac_procurement.their_orders:take",),
    ),
    number=text("Order", 80, uses=Use.LIST | Use.SEARCH),
    their_status=text("Status there", 40, uses=Use.LIST | Use.FILTER),
    ordered_on=day("Ordered", uses=Use.LIST | Use.FILTER),
    expected_on=day("Expected", uses=Use.LIST | Use.FILTER),
    project_id=reference(
        "Project",
        why="ours, as the other application was told it",
        of="projects.project",
        kept="project_name",
        uses=Use.PAGE | Use.FILTER,
    ),
    project_number=text("Project number", 40, uses=Use.LIST | Use.SEARCH),
    project_name=text("Project name", 200, uses=Use.LIST),
    removed=flag("Removed there", False, uses=Use.LIST | Use.FILTER),
    source=text("From", 120, uses=Use.LIST | Use.FILTER),
)


def _project(db: Any, tenant_id: UUID, said: object) -> Any:
    try:
        wanted = UUID(str(said))
    except ValueError:
        return None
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
            chooses_for="procurement",
        ),
    )
    if not page.rows:
        return None
    # a reader says a number as text
    return SimpleNamespace(**{**page.rows[0], "id": wanted})


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``: the order as the other application now says it.
    Older news than what is held never reaches this: the integrator drops it."""
    said = record.payload
    row = db.scalar(
        select(TheirOrder)
        .where(
            TheirOrder.tenant_id == record.tenant_id,
            TheirOrder.source == str(said["source_application"]),
            TheirOrder.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if said.get("deleted"):
        if row is not None:
            row.removed = True
            row.read_at = datetime.now(UTC)
            db.flush()
        return
    sent = said["record"]
    project = _project(db, record.tenant_id, sent.get("project"))
    if row is None:
        # told under no project of ours: it isn't for us, and isn't kept
        if project is None:
            return
        row = TheirOrder(
            tenant_id=record.tenant_id,
            source=str(said["source_application"]),
            other_id=str(said["id"]),
        )
        db.add(row)
    row.number = str(sent.get("number") or "")[:80] or "Unnumbered"
    row.their_status = str(sent.get("status") or "")[:40] or None
    row.ordered_on, row.expected_on = (
        date.fromisoformat(sent[name]) if sent.get(name) else None
        for name in ("ordered_on", "expected_on")
    )
    row.project_id = None if project is None else project.id
    row.project_number = None if project is None else project.code
    row.project_name = None if project is None else project.name
    row.removed = False
    row.read_at = datetime.now(UTC)
    db.flush()


__all__ = ["READ_RIGHT", "take"]
