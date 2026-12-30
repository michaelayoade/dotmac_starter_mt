"""The flow of the other application's work orders, for an application that
composes ``with_their_work(module)`` (``their_work_composed``). Off until a
person turns it on. This file is the link to the integrator: nothing else in work
orders knows it."""

from __future__ import annotations

import sys
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.mapping import RecordLink
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModuleManifest, ModulePlane
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_work_orders import their_work
from dotmac_work_orders.models import TheirVisit
from dotmac_work_orders.their_work_composed import with_their_work

#: The integrator's kind for one project here and there.
_PROJECT: Final = "project"


def _matched(db: Any, row: Any) -> set[str]:
    if not row.their_project:
        return set()
    theirs = connections.reading_from(db, row.tenant_id, row.source)
    found = db.scalars(
        select(RecordLink.own_id).where(
            RecordLink.tenant_id == row.tenant_id,
            RecordLink.installation_id.in_(theirs),
            RecordLink.kind == _PROJECT,
            RecordLink.other_id == row.their_project,
            RecordLink.ended_at.is_(None),
        )
    )
    return {str(own) for own in found if own}


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``."""
    row = their_work.take(db, record)
    if row is not None:
        project = their_work.ours(db, row.tenant_id, _matched(db, row))
        their_work.set_project(row, project)
        db.flush()


def match_projects(db: Any, tenant_id: UUID) -> int:
    """A project taken, or a match undone, after the row arrived."""
    changed = 0
    # asked once for each project of theirs, not once for each row
    found: dict[tuple[str, str], Any] = {}
    for row in db.scalars(
        select(TheirVisit).where(
            TheirVisit.tenant_id == tenant_id,
            TheirVisit.their_project.is_not(None),
        )
    ):
        pair = (row.source, row.their_project)
        if pair not in found:
            found[pair] = their_work.ours(db, tenant_id, _matched(db, row))
        changed += their_work.set_project(row, found[pair])
    db.flush()
    return changed


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"work_orders": match_projects(db, scope.tenant_id)})


THEIR_WORK: Final = FlowSpec(
    code="their_work_orders",
    label=LocalizedText("work_orders.flow.their_work", "Work orders"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="work_orders",
    source_application="",
    apply=take,
    record_kinds=(),
    one_connection=True,
)


module: Final = ModuleManifest(
    code="work_orders_their_work",
    version="0.1.0",
    joins=("work_orders", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, THEIR_WORK),),
    # the link's own job: it reads the integrator's matches
    job_package="dotmac_work_orders",
    jobs=(
        JobSpec(
            code="their_work_projects",
            handler="dotmac_work_orders.their_work_feed:job",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            description="Name the project on the other application's work orders.",
        ),
    ),
)

__all__ = ["THEIR_WORK", "match_projects", "module", "take", "with_their_work"]
